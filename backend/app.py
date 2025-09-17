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
from pq_crypto import aes_encrypt, aes_decrypt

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

# ==============================
# Register & Login (old style)
# ==============================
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

        hashed_pw = generate_password_hash(password)
        users_collection.insert_one({"username": username, "password": hashed_pw})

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

# ==============================
# Rooms
# ==============================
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

# ==============================
# Messages
# ==============================
@app.route("/messages", methods=["GET"])
def get_messages():
    room = request.args.get("room")
    if not room:
        return jsonify({"error": "Room required"}), 400

    msgs = []
    for m in messages_collection.find({"room": room}):
        doc = {
            "id": str(m.get("_id")),
            "room": m.get("room"),
            "sender": m.get("sender"),
            "timestamp": m.get("timestamp"),
            "encrypted": m.get("encrypted", False)
        }

        # decrypt room messages before sending
        if m.get("encrypted") and m.get("room_ciphertext"):
            try:
                room_rec = rooms_collection.find_one({"name": room})
                if room_rec and "room_key" in room_rec:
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
            doc["text"] = m.get("text", "")
        msgs.append(doc)

    return jsonify({"messages": msgs}), 200

# ==============================
# Socket.IO
# ==============================
@socketio.on("join")
def on_join(data):
    username = data.get("username")
    room = data.get("room")
    join_room(room)
    emit("message", {"username": "System", "text": f"{username} has joined."}, room=room)

@socketio.on("send_message")
def handle_message(data):
    username = data.get("username")
    room = data.get("room")
    text = data.get("text")
    timestamp = datetime.utcnow().isoformat()

    if not username or not room or text is None:
        emit("error", {"error": "Missing fields"})
        return

    room_doc = rooms_collection.find_one({"name": room})
    if room_doc and "room_key" in room_doc:
        try:
            room_key = base64.b64decode(room_doc["room_key"])
            enc = aes_encrypt(room_key, text.encode("utf-8"))

            # Store only encrypted in DB
            message_doc = {
                "sender": username,
                "room": room,
                "room_nonce": base64.b64encode(enc["nonce"]).decode("ascii"),
                "room_ciphertext": base64.b64encode(enc["ciphertext"]).decode("ascii"),
                "timestamp": timestamp,
                "encrypted": True
            }
            messages_collection.insert_one(message_doc)

            # Emit plaintext to chat
            emit("message", {"sender": username, "text": text, "timestamp": timestamp}, room=room)

        except Exception as e:
            print("Room encryption error:", e)
            emit("error", {"error": "Room encryption failed"})
        return

    # fallback: plaintext
    messages_collection.insert_one({
        "username": username,
        "room": room,
        "text": text,
        "timestamp": timestamp,
        "encrypted": False
    })
    emit("message", {"username": username, "text": text, "timestamp": timestamp}, room=room)

if __name__ == "__main__":
    print("Starting Flask-SocketIO server on http://localhost:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)
