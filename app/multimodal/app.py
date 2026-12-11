from flask import Flask, request, jsonify, send_from_directory, url_for
#from flask_cors import CORS
from dotenv import load_dotenv
import os
import logging
from werkzeug.utils import secure_filename
from chat_completion import ChatCompletion
import json

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

# # Check critical environment variables
# required_env_vars = [
#     "SPEECH_KEY", "SPEECH_REGION", "AZURE_WHISPER_KEY", "AZURE_WHISPER_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT",
#     "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_VERSION"
# ]
# missing_vars = [var for var in required_env_vars if not os.getenv(var)]
# if missing_vars:
#     logger.error(f"Missing required environment variables: {', '.join(missing_vars)}")
#     raise ValueError(f"Missing required environment variables: {', '.join(missing_vars)}")

# Initialize Flask app
app = Flask(__name__)
#CORS(app)  # Enable CORS for all routes

# Configure upload settings
UPLOAD_FOLDER = 'uploads'
CREATE_FOLDER = 'create'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'mp3', 'wav'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['CREATE_FOLDER'] = CREATE_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024  # 200MB limit

# Initialize ChatCompletion
chat_completion = ChatCompletion()

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/chat', methods=['POST'])
def chat():
    try:
        prompt_chat = None
        uploaded_file = None
        messages_hist = []
        file_path = None

        if request.content_type.startswith('multipart/form-data'):
            prompt_chat = request.form.get('message')
            if 'uploaded_file' in request.files:
                uploaded_file = request.files['uploaded_file']
                if uploaded_file.filename != '' and allowed_file(uploaded_file.filename):
                    filename = secure_filename(uploaded_file.filename)
                    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                    uploaded_file.save(file_path)
            messages_hist = json.loads(request.form.get('history', '[]'))
        else:
            data = request.json
            prompt_chat = data.get('message')
            messages_hist = json.loads(data.get('history', '[]'))

        # Call the ChatCompletion response method
        bot_reply = chat_completion.generate_response(prompt_chat, file_path, messages_hist)

        # Ensure bot_reply is JSON-serializable
        if isinstance(bot_reply, str):
            return jsonify({"response": bot_reply})
        elif isinstance(bot_reply, dict) and 'file_url' in bot_reply:
          #  image_url = url_for('get_image_url', filename=bot_reply['file_url'], _external=True)
          #  bot_reply['file_url'] = image_url
            return jsonify(bot_reply)
        else:
            return jsonify({"error": "Unexpected response type from ChatCompletion"}), 500

    except Exception as e:
        logger.error(f"An error occurred: {str(e)}")
        return jsonify({"error": f"An error occurred: {str(e)}"}), 500
    

@app.route('/upload', methods=['POST'])    
def upload_file():
    if 'file' not in request.files:
        return 'No file part', 400
    file = request.files['file']
    if file.filename == '':
        return 'No selected file', 400
    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], 'images', filename))
        return 'File uploaded successfully', 200
    return 'File type not allowed', 400


@app.route('/images/<filename>')
def serve_image(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)


@app.route('/get_image_url/<filename>')
def get_image_url(filename):
    image_url = url_for('serve_image', filename=filename, _external=True)
    return {'image_url': image_url}
  

# @app.route('/audio/<path:filename>')
# def serve_image(filename):
#     return send_from_directory(app.config['UPLOAD_FOLDER'], filename)    

if __name__ == '__main__':
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    os.makedirs(CREATE_FOLDER, exist_ok=True)
    # os.makedirs(os.path.join(UPLOAD_FOLDER, 'audio'), exist_ok=True)
    app.run(debug=True)
