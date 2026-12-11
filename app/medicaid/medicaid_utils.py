import json
import re

import pdfplumber
import tiktoken
from docx import Document

from app.config import Config
from azure.core.exceptions import ResourceNotFoundError

from azure.storage.blob import BlobServiceClient

from langchain_openai import AzureOpenAIEmbeddings
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

global_config = Config()


# Embeddings model
embeddings = AzureOpenAIEmbeddings(
    model=global_config.DEPLOYMENT_NAME_EMBED,
    azure_endpoint=global_config.AZURE_OPENAI_ENDPOINT,
    api_key=global_config.AZURE_OPENAI_API_KEY,
    openai_api_version=global_config.AZURE_OPENAI_API_VERSION, 
)

# Initialize the Azure Search client
search_client = SearchClient(
    endpoint=global_config.SEARCH_ENDPOINT,
    index_name='medicaid-001',   # Change to new index
    credential=AzureKeyCredential(global_config.SEARCH_KEY)
)


def remove_extra_spaces(text):
    res = re.sub(r'\n\s*\n+', '\n', text)
    return res

def remove_special_char(text):
    pattern = r'[^a-zA-Z0-9\s.=><@&*,_:;%/!?\'\"\(\)]'
    text = re.sub(pattern, '', text)
    return text

def extract_dox_tables(file_stream_):
    doc = Document(file_stream_)
    paragraphs = doc.paragraphs
    tbls = ''
    counter = 0
    for table in doc.tables:
        rows = []
        for row in table.rows:
            temp = ''
            for cell in row.cells:
                if cell.text.strip():
                    temp += cell.text.strip() + ','
            if temp:
                rows.append(temp)
        if len(rows) > 1:
            tbl_ = '\n'.join(rows)
            temp_text = ''
            for i, para in enumerate(paragraphs):
                if para._element == table._element.getprevious(): 
                    while i > 0:
                        temp_text = paragraphs[i].text.strip()
                        if temp_text:
                            tbl_ = temp_text + '\n' + tbl_
                            break
                        i -= 1
            tbl_ = tbl_ + "___x___"
            tbls += tbl_
            counter += 1
    if tbls:
        tbls = remove_extra_spaces(tbls)
        tbls = remove_special_char(tbls)
    tables_list = []
    for i in tbls.split('___x___'):
        if i:
            tables_list.append(i)
    return tables_list


def extract_docx(file_stream):
    document = Document(file_stream)
    paras = []
    for para in document.paragraphs:
        para = para.text.strip()
        paras.append(para)
    text = "\n".join(paras)
    text = remove_extra_spaces(text)
    text = remove_special_char(text)

    tables_ = extract_dox_tables(file_stream)
    tables_text = "\n".join(tables_)
    final_text = text + "\n" + tables_text

    return final_text

def extract_pdf_content(file_stream):

    all_text = ""
    word_info = []

    with pdfplumber.open(file_stream) as pdf:
        for page in pdf.pages:
            # Extract plain text
            text = page.extract_text()
            if text:
                all_text += text + "\n"

            # Extract word-level details
            for word in page.extract_words():
                word_details = {
                    'text': word.get('text', ''),
                    'doctop': word.get('doctop', None),
                    'top': word.get('top', None),
                    'bottom': word.get('bottom', None),
                    'x0': word.get('x0', None),
                    'y0': word.get('y0', None),
                    'x1': word.get('x1', None),
                    'y1': word.get('y1', None),
                }
                word_info.append(word_details)

    return all_text


def generate_links(doc_name):
    """
    Generate links based on document names and types from an Azure index.
    
    The function:
    - Processes only PDF documents with valid numerical title (APL 24-XXX does not work)
    - Extracts partial document name (expects a format like "APL ##-###").
    - For pdfs before 2024, uses folder "APL<year>" (e.g., APL2021).
    - For 2024 and later, uses folder "APL%20<year>" (e.g., "APL%202025").
    
    Returns:
        A list of generated links.
    """
    link = ""
    base_url = "http://www.dhcs.ca.gov/formsandpubs/Documents/MMCDAPLsandPolicyLetters"
    match = re.search(r'APL\s*(\d{2}-\d{3})', doc_name)
    if not match:
        pass  # Skip if the year isn't found
    else:
        apl_file_name = "APL" + match.group(1) + ".pdf" 
        year_short = match.group(1)[:2] # 21 from "21-011"
        year_full = int("20" + year_short)

        folder = f"APL{year_full}" if year_full < 2024 else f"APL%20{year_full}"

        link = f"{base_url}/{folder}/{apl_file_name}"

    
    return link


def count_tokens(text):
 
    encoding = tiktoken.get_encoding("cl100k_base")
    num_tokens = len(encoding.encode(text))
    return num_tokens

def truncate_prompt(messages, max_tokens):
    total_tokens = 0
    trimmed_messages = []
    truncated_string = ""
    for message in reversed(messages):
        message_tokens = count_tokens(message) 
        if total_tokens + message_tokens > max_tokens:
            break
        # Add the current message to the list of trimmed messages
        trimmed_messages.insert(0, message) 
        total_tokens += message_tokens
    
    truncated_string = "".join(trimmed_messages)
    return truncated_string


def user_blob_exists(user_id: str) -> bool:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"history/{user_id}.json"
    blobs_list = container_client.list_blobs(name_starts_with=blob_name)
    for blob in blobs_list:
        if blob.name == blob_name:
            return True
    return False


def save_to_blob(user_id: str, memory_content: str, blob_prefix) -> None:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    blob_name = f"{blob_prefix}/{user_id}.json"

    memory_data = {"memory": memory_content}
    memory_json = json.dumps(memory_data, indent=4)

    # Upload to blob 
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(memory_json, overwrite=True)

    print(f"Successfully saved {user_id} memory.")


def load_from_blob(user_id: str, blob_prefix) -> str:
    blob_service_client = BlobServiceClient.from_connection_string(global_config.AZURE_BLOB_STRING)
    container_client = blob_service_client.get_container_client(global_config.CONTAINER_NAME)
    
    try:
        blob_name = f"{blob_prefix}/{user_id}.json"

        blob_client = container_client.get_blob_client(blob_name)
        blob_data = blob_client.download_blob().readall()
        previous_memory_data = json.loads(blob_data)
        return previous_memory_data.get("memory", "")

    except ResourceNotFoundError:
        print(f"No Memory found for user {user_id}")
        return ""
    
def extract_document_name(query):
    """
    Extract the document name from the query if it exists.
    """
    match = re.search(r"document_name:(\S+)", query)  
    if match:
        return match.group(1)  # Return the extracted document name
    return None


def embed(text, embedding_model=embeddings):
    '''
    EMBED TEXT
    '''
    response = embeddings.embed_query(text)
    return response


def search_context(query, doc_name = None, k=10):
    links = []
    query_embed = embed(query)  # Vector embed user query
    results = search_client.search(
        search_text="", 
        vector_queries=[{
            "kind": "vector",
            "vector": query_embed,
            "fields": "content_vector",
            "k": k
        }]
    )
    
    # Extract document names and contents
    retrieved_docs = [
        {"document_name": doc.get("document_name", "Unknown"), "content": doc.get("content", "No Content")}
        for doc in results
    ]

    unique_links = set()

    for item in retrieved_docs:
        document_name = item.get("document_name")
        link = generate_links(document_name)
        unique_links.add(link)
    links = list(unique_links) 

    context = "\n\n".join([f"{doc['document_name']}: {doc['content']}" for doc in retrieved_docs])

    return context, links


def rag_search(query): 
    return search_context(query)

def get_document_names():
    results = search_client.search(search_text="")
    document_names = []
    for result in results:
        document_names.append(result["document_name"])
    return document_names

def get_document_content(query, file_name, k=1):
    query = embed(query)
    
    results = search_client.search(
        search_text=f"document_name:{file_name}*",  
        vector_queries=[{
            "kind": "vector",
            "vector": query,
            "fields": "content_vector",
            "k": k
        }]
    )
    # Extract document names and contents
    retrieved_docs = [
        {"document_name": doc.get("document_name", "Unknown"), "content": doc.get("content", "No Content")}
        for doc in results
    ]

    unique_links = set()

    for item in retrieved_docs[:k]:
        document_name = item.get("document_name")
        link = generate_links(document_name)
        unique_links.add(link)
    links = list(unique_links) 

    context = "\n\n".join([f"{doc['content']}" for doc in retrieved_docs[:k]])

    return context, links
