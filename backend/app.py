# app.py (updated)
from flask import Flask, request, jsonify
from flask_cors import CORS
from flask_jwt_extended import JWTManager, create_access_token
from pymongo import MongoClient
from werkzeug.security import generate_password_hash, check_password_hash
from flask_socketio import SocketIO, emit, join_room
from datetime import datetime
import base64
import os

# PQ crypto helpers (Kyber KEM + AES-GCM)
from pq_crypto import generate_kem_keypair, encapsulate, decapsulate, derive_aes_key, aes_encrypt, aes_decrypt

app = Flask(__name__)
app.config["SECRET_KEY"] = "supersecretkey"
app.config["JWT_SECRET_KEY"] = "jwt-secret-key"

CORS(app, supports_credentials=True)
jwt = JWTManager(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

client = MongoClient("mongodb+srv://Sarvesh:Veeravarsh123@cluster0.qeiy37p.mongodb.net/?retryWrites=true&w=majority")
db = client["pq_chat"]
users_collection = db["users"]
rooms_collection = db["rooms"]
messages_collection = db["messages"]

@app.route("/")
def home():
    return "Server running", 200

@app.route("/api/register", methods=["POST"])
def register():
    try:
        data = request.get_json()
        username = data.get("username")
        password = data.get("password")

        if not username or not password:
            return jsonify({"error": "Username and password required"}), 400

        if users_collection.find_one({"username": username}):
            return jsonify({"error": "User already exists"}), 400

        # Generate password hash
        hashed_pw = generate_password_hash(password)

        # Generate Kyber keypair for the user (dev only - private stored)
        pk_bytes, sk_bytes = generate_kem_keypair()
        pk_b64 = base64.b64encode(pk_bytes).decode("ascii")
        sk_b64 = base64.b64encode(sk_bytes).decode("ascii")

        users_collection.insert_one({
            "username": username,
            "password": hashed_pw,
            # WARNING: storing private key in DB in plaintext/base64 is for development only.
            "kyber_public_key": pk_b64,
            "kyber_private_key": sk_b64
        })
        return jsonify({"message": "User registered successfully"}), 201
    except Exception as e:
        print("Register error:", e)
        return jsonify({"error": "Server error during registration"}), 500

@app.route("/api/login", methods=["POST"])
def login():
    try:
        data = request.get_json()
        username = data.get("username")
        password = data.get("password")

        user = users_collection.find_one({"username": username})
        if not user or not check_password_hash(user["password"], password):
            return jsonify({"error": "Invalid username or password"}), 401

        token = str(create_access_token(identity=username))
        return jsonify({"username": username, "token": token}), 200
    except Exception as e:
        print("Login error:", e)
        return jsonify({"error": "Server error during login"}), 500

# Rooms
@app.route("/rooms", methods=["GET"])
def get_rooms():
    rooms = list(rooms_collection.find({}, {"_id": 0, "room_key": 0}))  # hide room_key
    return jsonify({"rooms": rooms}), 200

@app.route("/create_room", methods=["POST"])
def create_room():
    data = request.get_json()
    room_name = data.get("room_name")
    if not room_name:
        return jsonify({"error": "Room name required"}), 400
    if rooms_collection.find_one({"name": room_name}):
        return jsonify({"error": "Room already exists"}), 400

    # Generate a symmetric room key (dev only: stored in DB)
    room_key = os.urandom(32)
    room_key_b64 = base64.b64encode(room_key).decode("ascii")

    rooms_collection.insert_one({"name": room_name, "room_key": room_key_b64})
    socketio.emit("room_created", {"name": room_name})  # broadcast new room
    return jsonify({"message": "Room created successfully"}), 201

@app.route("/delete_room", methods=["POST"])
def delete_room():
    data = request.get_json()
    room_name = data.get("room_name")
    if not room_name:
        return jsonify({"error": "Room name required"}), 400
    if not rooms_collection.find_one({"name": room_name}):
        return jsonify({"error": "Room does not exist"}), 404

    rooms_collection.delete_one({"name": room_name})
    messages_collection.delete_many({"room": room_name})
    socketio.emit("room_deleted", {"room_name": room_name})  # broadcast deleted room
    return jsonify({"message": "Room deleted successfully"}), 200

@app.route("/messages", methods=["GET"])
def get_messages():
    """
    Query params:
      - room (required)
      - username (optional) -> if provided, server attempts to decrypt messages for that user
    """
    room = request.args.get("room")
    username = request.args.get("username")  # optional
    if not room:
        return jsonify({"error": "Room required"}), 400

    msgs_cursor = messages_collection.find({"room": room}, {"_id": 1})
    msgs = []
    # fetch user private key if provided
    user_sk_b64 = None
    if username:
        user = users_collection.find_one({"username": username})
        if user and "kyber_private_key" in user:
            user_sk_b64 = user["kyber_private_key"]

    # retrieve full messages and attempt decryption if possible
    for m in messages_collection.find({"room": room}):
        doc = {
            "id": str(m.get("_id")),
            "room": m.get("room"),
            "sender": m.get("sender"),
            "timestamp": m.get("timestamp"),
            "encrypted": m.get("encrypted", False)
        }

        # One-to-one encrypted message (has recipient + KEM fields)
        if m.get("encrypted") and m.get("recipient"):
            # If username is the recipient and we have sk, attempt decapsulation + AES decrypt
            if username and m.get("recipient") == username and user_sk_b64:
                try:
                    kem_ct = base64.b64decode(m["kem_ciphertext"])
                    nonce = base64.b64decode(m["aes_nonce"])
                    ct = base64.b64decode(m["aes_ciphertext"])
                    sk_bytes = base64.b64decode(user_sk_b64)
                    ss = decapsulate(sk_bytes, kem_ct)
                    aes_key = derive_aes_key(ss)
                    plaintext = aes_decrypt(aes_key, nonce, ct).decode("utf-8")
                    doc["text"] = plaintext
                except Exception as e:
                    doc["text"] = "[decryption failed]"
            else:
                # return encrypted metadata only
                doc["text"] = "[encrypted message]"
        # Room-encrypted message (encrypted with room symmetric key)
        elif m.get("encrypted") and m.get("room_ciphertext"):
            try:
                room_rec = rooms_collection.find_one({"name": room})
                if room_rec and "room_key" in room_rec and username:
                    room_key = base64.b64decode(room_rec["room_key"])
                    nonce = base64.b64decode(m["room_nonce"])
                    ct = base64.b64decode(m["room_ciphertext"])
                    plaintext = aes_decrypt(room_key, nonce, ct).decode("utf-8")
                    doc["text"] = plaintext
                else:
                    doc["text"] = "[encrypted room message]"
            except Exception:
                doc["text"] = "[decryption failed]"
        else:
            # legacy plaintext messages or unencrypted
            doc["text"] = m.get("text", "")
        msgs.append(doc)

    return jsonify({"messages": msgs}), 200

# Socket.IO
@socketio.on("join")
def on_join(data):
    username = data.get("username")
    room = data.get("room")
    join_room(room)
    emit("message", {"username": "System", "text": f"{username} has joined."}, room=room)

@socketio.on("send_message")
def handle_message(data):
    """
    Expected data:
      - username (sender)
      - room
      - text
      - optional: recipient (username) -> for direct one-to-one encrypted messages
    """
    username = data.get("username")
    room = data.get("room")
    text = data.get("text")
    recipient = data.get("recipient")  # optional: for 1:1
    timestamp = datetime.utcnow().isoformat()

    if not username or not room or text is None:
        emit("error", {"error": "Missing fields"})
        return

    # If a recipient is provided -> do KEM encapsulate with recipient public key (Kyber)
    if recipient:
        recipient_user = users_collection.find_one({"username": recipient})
        if not recipient_user or "kyber_public_key" not in recipient_user:
            emit("error", {"error": "Recipient public key not found"})
            return

        try:
            pk_b64 = recipient_user["kyber_public_key"]
            pk_bytes = base64.b64decode(pk_b64)

            # KEM encapsulate -> return kem_ct and shared secret
            kem_ct, ss = encapsulate(pk_bytes)
            aes_key = derive_aes_key(ss)
            enc = aes_encrypt(aes_key, text.encode("utf-8"))

            message_doc = {
                "sender": username,
                "room": room,
                "recipient": recipient,
                "kem_ciphertext": base64.b64encode(kem_ct).decode("ascii"),
                "aes_nonce": base64.b64encode(enc["nonce"]).decode("ascii"),
                "aes_ciphertext": base64.b64encode(enc["ciphertext"]).decode("ascii"),
                "timestamp": timestamp,
                "encrypted": True
            }
            messages_collection.insert_one(message_doc)
            emit("message", {"sender": username, "text": "[encrypted 1:1 message]", "timestamp": timestamp}, room=room)
        except Exception as e:
            print("Encryption error:", e)
            emit("error", {"error": "Encryption failed"})
        return

    # Otherwise treat as room message -> encrypt with room symmetric key (dev)
    room_doc = rooms_collection.find_one({"name": room})
    if room_doc and "room_key" in room_doc:
        try:
            room_key = base64.b64decode(room_doc["room_key"])
            enc = aes_encrypt(room_key, text.encode("utf-8"))
            message_doc = {
                "sender": username,
                "room": room,
                "room_nonce": base64.b64encode(enc["nonce"]).decode("ascii"),
                "room_ciphertext": base64.b64encode(enc["ciphertext"]).decode("ascii"),
                "timestamp": timestamp,
                "encrypted": True
            }
            messages_collection.insert_one(message_doc)
            emit("message", {"sender": username, "text": "[encrypted room message]", "timestamp": timestamp}, room=room)
        except Exception as e:
            print("Room encryption error:", e)
            emit("error", {"error": "Room encryption failed"})
        return

    # fallback: plaintext (legacy)
    messages_collection.insert_one({"username": username, "room": room, "text": text, "timestamp": timestamp, "encrypted": False})
    emit("message", {"username": username, "text": text, "timestamp": timestamp}, room=room)

if __name__ == "__main__":
    print("Starting Flask-SocketIO server on http://localhost:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)
