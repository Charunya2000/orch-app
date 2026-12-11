
import os
from dotenv import load_dotenv
from dotenv import dotenv_values
#from azure.cognitiveservices.speech import SpeechConfig, SpeechSynthesizer, AudioConfig
#from azure.cognitiveservices.speech.audio import AudioOutputConfig
import os
import asyncio
import numpy as np
import logging
from openai import AzureOpenAI
import json
import base64
import sys
import tempfile
#from pydub import AudioSegment
#from pydub.playback import play
import subprocess
from PIL import Image
import re
import requests
import datetime
import io
import uuid


import util

class ChatCompletion:
    def __init__(self):
        # Load environment variables from  file
        
# Envirnmental Variables 
       # config = dotenv_values("_config/_config.env")
        self.api_key = os.getenv('AZURE_OPENAI_API_KEY')
        self.endpoint = os.getenv('AZURE_OPENAI_ENDPOINT')
        self.deployment = os.getenv('AZURE_OPENAI_DEPLOYMENT')
        self.api_version = os.getenv('AZURE_OPENAI_API_VERSION')


        self.endpoint_whisper = os.getenv("AZURE_WHISPER_ENDPOINT")
        self.api_key_whisper = os.getenv("AZURE_WHISPER_KEY")

        self.speech_key = os.getenv("AZURE_SPEECH_KEY")
        self.speech_region = os.getenv("AZURE_SPEECH_REGION")
        self.speechtotext = os.getenv("AZURE_SPEECHTOTEXT")

        #self.stt_endpoint
        #self.tts_endpoint

        if not self.api_key or not self.endpoint or not self.deployment or not self.api_version:
            raise ValueError("Missing required Azure OpenAI environment variables")
        
        self.create_folder = os.path.join(os.getcwd(), 'create')
        os.makedirs(self.create_folder, exist_ok=True)

        # Initialize Azure OpenAI client
        self.client = AzureOpenAI(
            azure_endpoint=self.endpoint,
            api_key=self.api_key,
            api_version=self.api_version,
        )


        # Initialize Azure OpenAI client
        self.client_dalle = AzureOpenAI(
             azure_endpoint=self.endpoint_whisper,
             api_key=self.api_key_whisper,
             api_version="2024-02-01",
         )

        # # Initialize Azure OpenAI client
        self.client_whisper = AzureOpenAI(
             azure_endpoint=self.endpoint_whisper,
             api_key=self.api_key_whisper,
             api_version="2024-06-01",
         )
        

    def generate_response(self, prompt_chat, uploaded_file=None, messages_hist=None):
        """
        Decide whether to process text, audio, image, or create an image based on the input.
        """
        # Handle uploaded file
        if uploaded_file:
            if isinstance(uploaded_file, str):
                file_path = uploaded_file
            elif hasattr(uploaded_file, 'filename'):
                file_path = uploaded_file.filename
            else:
                raise ValueError("Unsupported file type")

            file_extension = os.path.splitext(file_path)[1].lower()

            if file_extension in ['.png', '.jpg', '.jpeg']:
                return self.process_image(prompt_chat, uploaded_file, messages_hist)
            elif file_extension in ['.mp3', '.wav']:
                return self.process_speech_to_english(prompt_chat, uploaded_file, messages_hist)

        # Check if the prompt is explicitly asking to create an image
        if "create" in prompt_chat.lower() and "image" in prompt_chat.lower():
            prompt_image = self.process_text(f"Provide a concise description for creating an image based on this prompt: {prompt_chat}", messages_hist)
            image_result = self.process_text_to_image(prompt_image)
            return image_result
        
        model_response = self.process_text(f"Does the following prompt ask about creating an audio file? If yes, start the response with yes other wise start with NO: {prompt_chat}")
        if "yes" in model_response.lower():
             prompt_audio_creation = f"Return only the text that needs to be in an audio file, start with the text part that should be in audio, do not start with any premable like like I'm unable to create audio files directly, just extract the text"
             text_for_audio = self.process_text(prompt_audio_creation, messages_hist)
       
             return self.process_textinput_and_audiooutput(text_for_audio)
        
        #Check if the prompt requires a chart flow process to be created
        # flowchart_check_response = self.process_text(f"Does the following prompt require a flow process, XML code? If yes, start with yes otherwise say NO.: {prompt_chat}")
        # if "yes" in flowchart_check_response.lower():
        #     #prompt_flow_system = f"As an AI solution architecture, always provide XML code for process flow plus an instruction on how to add this code to confluence page. : {prompt_chat}"
        #     return  self.process_text(prompt_chat, messages_hist)  

        # For all other cases, process as text
        return self.process_text(prompt_chat, messages_hist)

    def process_text(self, text, messages_hist=None, role_desc_system=None):
        """
        Process a text-based input using Azure OpenAI's chat completions.
        """
        if messages_hist is None:
            messages_hist = []

        # Add the new user message to the conversation history
        messages_hist.append({
            "role": "user",
            "content": text,
        })

        # Add a system role description if provided
        if role_desc_system:
            messages_hist.append({
                "role": "system",
                "content": role_desc_system,
            })

        try:
            # Log request payload for debugging
            #self.logger.info(f"Sending request: {messages_hist}")

            # Call Azure OpenAI's chat completion API
            llm_response = self.client.chat.completions.create(
                 model=self.deployment,
                 messages=messages_hist,
                 max_tokens=2000,
                 temperature=0.1,
             )
           # self.logger.info(f"Raw Response: {response}")
            # Extract content from response
            content_out = llm_response.choices[0].message.content
            return content_out

        except Exception as e:
            # Log the error and return a meaningful message
            #self.logger.error(f"Error processing text: {str(e)}")
            return f"Error processing text: {str(e)}"

    def process_image(self, prompt_chat, uploaded_file, messages_hist):
        """
        Process an image file.
        """
        try:
            # Placeholder: Add actual image processing logic here
            base64_image = util.open_image_as_base64(uploaded_file)
            
            messages = []
             
            messages.append({
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"{prompt_chat} : \n\n describe the image"
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"{base64_image}"},
                    },
                ],
            })

            llm_response = self.client.chat.completions.create(
                 model=self.deployment,
                 messages=messages,
                 max_tokens=2000,
                 temperature=0.1,
             )
            
            image_content = llm_response.choices[0].message.content

            #prompt_enhace = f"{prompt_chat}: \n\n {image_content}"
            return  image_content #self.process_text(prompt_enhace, messages_hist)

        except Exception as e:
            return f"Error processing image: {str(e)}"
        
    def process_text_to_image(self, prompt_image):
        try:
            result = self.client_dalle.images.generate(
                model="dall-e-aisvc", 
                prompt=prompt_image,
                n=1,
            )

            json_response = json.loads(result.model_dump_json())
            image_url = json_response["data"][0]["url"]
            image_content = requests.get(image_url).content

            # Generate a unique filename
            filename = f"generated_image_{uuid.uuid4()}.png"
            file_path = os.path.join(self.create_folder, filename)

            # Save the image
            img = Image.open(io.BytesIO(image_content))
            img.save(file_path, format="PNG")

            # Generate a relative URL for the file
            relative_url = file_path #filename #file_path #f"images/{filename}"

            return {
                 "response": f"Image generated successfully",
                 "file_url": relative_url
            }
        
        except Exception as e:
            logging.error(f"Error generating image: {str(e)}")
            return {
                "text": f"Error generating image: {str(e)}",
                "file_url": None
            }
        
    def process_speech_to_english(self, text, uploaded_file_audio, messages_hist):
        
            #st.write(f"tempfile: {temp_file_path, file_extension}")
            # Call the Whisper API
            result = self.client_whisper.audio.transcriptions.create(
                    file=open(uploaded_file_audio, "rb"),
                    model="whisper-aisvc",
                    prompt=f"{text}\n Transcribe everything"
                )
            
            transcription_text = result.text
            
            # Use Azure OpenAI to detect the language of the transcription
            prompt_lang_detect = f"Detect the language of the following text, only return the language codes: {transcription_text}"

            detected_language = self.process_text(prompt_lang_detect)
            
            # Check if the transcription is in English
            if detected_language != 'en':
                # Translate the transcription to English
                prompt_translate = f"You are a translator. If the text is not in English, translate all these texts to English and only \
                return the translated text. Do not type anything other than the translated text, otherwise return nothing: {transcription_text}"
                translated_text = self.process_text(prompt_translate)
                combined_text = f"Here is the transcribed text in the original audio:\n\n {transcription_text}. \n\n Here is the translation in English: \n\n {translated_text}"
            else:
                combined_text = f"Here is the transcribed text:\n\n {transcription_text}"
        
        
            return transcription_text #combined_text #process_text(combined_text, messages_hist)
    

    def process_textinput_and_audiooutput(self, text_for_audio):
       
        ### text from prompt
        # Generate a unique filename
        filename = f"generated_audio_{uuid.uuid4()}.wav"
        output_audio_file_path = os.path.join(self.create_folder, filename)
        
        command = [
        "curl", "--location", "-X", "POST",
        "{self.speechtotext}",
        "-H", f"Ocp-Apim-Subscription-Key: {self.speech_key}",
        "-H", "Content-Type: application/ssml+xml",
        "-H", "X-Microsoft-OutputFormat: riff-24khz-16bit-mono-pcm",
        "--data-raw", f"<speak version='1.0' xml:lang='en-US'><voice xml:lang='en-US' xml:gender='Female' name='en-US-JennyNeural'>{text_for_audio}</voice></speak>",
        "-o", output_audio_file_path
    ]
        result = subprocess.run(command, capture_output=True, text=True)
        #return result.stdout
    
        return {
                 "response": f"audio generated successfully {result.stdout}",
                 "file_url": output_audio_file_path
            }
    
    