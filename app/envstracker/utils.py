import os
import requests
from bs4 import BeautifulSoup
from typing import List, Dict, Optional, Any, Union
import json
import logging
import pandas as pd
from datetime import datetime
from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.errors import PyMongoError, ConnectionFailure, DuplicateKeyError
from langchain_openai import AzureChatOpenAI
#import certifi

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)



def _load_config_from_file():
    """Load configuration from properties file"""
    config = {}
    config_path = "_config/config.properties"
    
    if not os.path.exists(config_path):
        logger.warning(f"Config file not found: {config_path}")
        return config
    
    try:
        with open(config_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    config[key.strip()] = value.strip()
    except Exception as e:
        logger.error(f"Failed to load config: {e}")
    
    return config


# (current): Use properties file
#global_config = type('Config', (), _load_config_from_file())()

# (when running from app)
from app.config import Config
global_config = Config()



class GeneralUtils:
    """General utilities for common operations (LLM, file I/O, etc.)"""
    
    def __init__(self):
        """Initialize with configuration"""
        self.config = global_config
    
    def get_llm_client(self, max_tokens: int = 4000, temperature: float = 0) -> Optional[AzureChatOpenAI]:
        """
        Initialize Azure OpenAI LLM client
        
        Args:
            max_tokens: Maximum tokens for completion (default: 4000)
            temperature: Sampling temperature (default: 0)
            
        Returns:
            AzureChatOpenAI instance or None if config missing
        """
        try:
            endpoint = getattr(self.config, 'AZURE_OPENAI_ENDPOINT', None)
            api_key = getattr(self.config, 'AZURE_OPENAI_API_KEY', None)
            api_version = getattr(self.config, 'AZURE_OPENAI_API_VERSION', '2024-02-15')
            deployment = getattr(self.config, 'DEPLOYMENT_NAME_GEN', 'gpt-4o')
            
            if not endpoint or not api_key:
                logger.warning("Azure OpenAI credentials not configured")
                return None
            
            llm = AzureChatOpenAI(
                azure_endpoint=endpoint,
                api_key=api_key,
                api_version=api_version,
                deployment_name=deployment,
                temperature=temperature,
                max_tokens=max_tokens,
                max_retries=2
            )
            
            logger.info(f"LLM client initialized: {deployment} (max_tokens={max_tokens})")
            return llm
            
        except Exception as e:
            logger.error(f"Failed to initialize LLM: {e}")
            return None
    
    def save_to_json(self, data: Dict, output_file: str, output_dir: str = "data/envcharts") -> str:
        """
        Save data to JSON file
        
        Args:
            data: Data to save
            output_file: Output filename
            output_dir: Output directory (relative to project root)
            
        Returns:
            Full path to saved file
        """
        full_dir = os.path.join(os.path.dirname(__file__), f'../../{output_dir}')
        os.makedirs(full_dir, exist_ok=True)
        
        output_path = os.path.join(full_dir, output_file)
        
        with open(output_path, 'w') as f:
            json.dump(data, f, indent=2)
        
        logger.info(f"Saved to: {output_path}")
        return output_path
    
    def read_excel(self, file_path: str, sheet_name: Any = 0) -> pd.DataFrame:
        """
        Read Excel file into DataFrame
        
        Args:
            file_path: Path to Excel file
            sheet_name: Sheet name or index (default: 0 = first sheet)
            
        Returns:
            DataFrame with Excel data
        """
        try:
            df = pd.read_excel(file_path, sheet_name=sheet_name)
            logger.info(f"Read Excel: {file_path}, shape: {df.shape}")
            return df
        except Exception as e:
            logger.error(f"Failed to read Excel: {e}")
            raise
    
    def get_excel_sheets(self, file_path: str) -> List[str]:
        """
        Get list of sheet names from Excel file
        
        Args:
            file_path: Path to Excel file
            
        Returns:
            List of sheet names
        """
        try:
            xl_file = pd.ExcelFile(file_path)
            logger.info(f"Excel sheets: {xl_file.sheet_names}")
            return xl_file.sheet_names
        except Exception as e:
            logger.error(f"Failed to get sheets: {e}")
            raise
    
    def excel_to_dict(self, df: pd.DataFrame, orient: str = 'records') -> List[Dict]:
        """
        Convert DataFrame to list of dictionaries
        
        Args:
            df: DataFrame to convert
            orient: Orientation ('records', 'list', 'dict')
            
        Returns:
            List of dictionaries (for 'records' orient)
        """
        return df.to_dict(orient=orient)
    
    def clean_excel_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Clean common Excel data issues
        
        Args:
            df: DataFrame to clean
            
        Returns:
            Cleaned DataFrame
        """
        # Remove completely empty rows/columns
        df = df.dropna(how='all')
        df = df.dropna(axis=1, how='all')
        
        # Strip whitespace from string columns
        for col in df.select_dtypes(include=['object']).columns:
            df[col] = df[col].str.strip() if df[col].dtype == 'object' else df[col]
        
        # Reset index
        df = df.reset_index(drop=True)
        
        logger.info(f"Cleaned data, new shape: {df.shape}")
        return df
    
    def filter_excel_rows(self, df: pd.DataFrame, column: str, values: List[Any]) -> pd.DataFrame:
        """
        Filter DataFrame by column values
        
        Args:
            df: DataFrame to filter
            column: Column name to filter on
            values: List of values to keep
            
        Returns:
            Filtered DataFrame
        """
        filtered = df[df[column].isin(values)]
        logger.info(f"Filtered from {len(df)} to {len(filtered)} rows")
        return filtered


# ============================================================================
# Confluence Utilities Class
# ============================================================================

class ConfluenceUtils:
    """General utilities for Confluence data extraction and LLM operations"""
    
    def __init__(self):
        """Initialize with configuration"""
        self.config = global_config
        self.confluence_token = getattr(self.config, 'CONFLUENCE_TOKEN', '')
        self.confluence_base_url = "https://confluence-aes.kp.org"
    
    def extract_page_id_from_url(self, confluence_url: str) -> str:
        """
        Extract Confluence page ID from URL
        
        Args:
            confluence_url: Full Confluence page URL
            
        Returns:
            Page ID as string
        """
        parts = confluence_url.split('/pages/')
        if len(parts) < 2:
            raise ValueError(f"Invalid Confluence URL: {confluence_url}")
        
        page_id = parts[1].split('/')[0]
        return page_id
    
    def fetch_confluence_page(self, page_url: str) -> Dict:
        """
        Fetch Confluence page content via REST API
        
        Args:
            page_url: Confluence page URL
            
        Returns:
            Dictionary with page data including HTML content
        """
        if not self.confluence_token:
            raise ValueError("CONFLUENCE_TOKEN not configured")
        
        page_id = self.extract_page_id_from_url(page_url)
        api_url = f"{self.confluence_base_url}/rest/api/content/{page_id}?expand=body.storage"
        
        headers = {
            'Authorization': f'Bearer {self.confluence_token}',
            'Content-Type': 'application/json'
        }
        
        logger.info(f"Fetching page: {page_id}")
        response = requests.get(api_url, headers=headers, timeout=30)
        
        if response.status_code != 200:
            raise Exception(f"API failed: {response.status_code} - {response.text[:200]}")
        
        return response.json()
    
    def extract_confluence_tables(self, page_url: str) -> List[Dict]:
        """
        Extract all tables from a Confluence page
        
        Args:
            page_url: Confluence page URL
            
        Returns:
            List of table dictionaries with headers and data
        """
        page_data = self.fetch_confluence_page(page_url)
        html_content = page_data['body']['storage']['value']
        
        soup = BeautifulSoup(html_content, 'html.parser')
        tables = soup.find_all('table')
        
        logger.info(f"Found {len(tables)} table(s)")
        
        result = []
        
        for idx, table in enumerate(tables):
            all_rows = table.find_all('tr')
            if not all_rows:
                continue
            
            # Extract headers
            first_row = all_rows[0]
            headers = []
            for cell in first_row.find_all(['th', 'td']):
                text = cell.get_text(separator='\n', strip=True)
                colspan = int(cell.get('colspan', 1))
                headers.extend([text] + [''] * (colspan - 1))
            
            # Extract data rows
            rows = []
            for row in all_rows[1:]:
                cells = []
                for cell in row.find_all(['td', 'th']):
                    # Handle date macro
                    date_tag = cell.find('time')
                    if date_tag and date_tag.get('datetime'):
                        date_value = date_tag.get('datetime', '').split('T')[0]
                        text = date_value if date_value else cell.get_text(separator='\n', strip=True)
                    # Handle status macro
                    elif cell.find('ac:structured-macro', {'ac:name': 'status'}):
                        status_tag = cell.find('ac:structured-macro', {'ac:name': 'status'})
                        status_param = status_tag.find('ac:parameter', {'ac:name': 'title'})
                        text = status_param.get_text(strip=True) if status_param else status_tag.get_text(separator=' ', strip=True)
                    else:
                        text = cell.get_text(separator='\n', strip=True)
                    
                    colspan = int(cell.get('colspan', 1))
                    cells.extend([text] + [''] * (colspan - 1))
                
                if cells:
                    rows.append(cells)
            
            table_dict = {
                'table_index': idx,
                'headers': headers,
                'data': rows,
                'rows': len(rows),
                'columns': len(headers)
            }
            
            result.append(table_dict)
            logger.info(f"  Table {idx}: {len(rows)} rows × {len(headers)} columns")
        
        return result


# ============================================================================
# MongoDB Utilities Class
# ============================================================================

class MongoDBUtils:
    """
    MongoDB utility class for environment tracker data operations.
    Handles connections, CRUD operations, indexing, and querying with best practices.
    """
    
    def __init__(self, db_name: str = "testenvtracker", connection_string: Optional[str] = None):
        """
        Initialize MongoDB connection
        
        Args:
            db_name: Database name (default: "testenvtracker")
            connection_string: MongoDB connection string (if None, reads from config)
        """
        self.config = global_config
        self.db_name = db_name
        self.client = None
        self.db = None
        
        # Get connection string from config or parameter
        if connection_string:
            self.connection_string = connection_string
        else:
            self.connection_string = getattr(self.config, 'AZURE_COSMOS_STRING', None)
        
        if not self.connection_string:
            logger.warning("MongoDB connection string not configured")
        else:
            self._connect()
    
    def _connect(self) -> bool:
        """
        Establish MongoDB connection with error handling and SSL support
        
        Returns:
            True if successful, False otherwise
        """
        try:
            # Check if we're connecting to Azure Cosmos DB (requires SSL)
            #is_cosmos = 'cosmos.azure.com' in self.connection_string
            
            # Configure SSL context for Azure Cosmos DB
            
            # Create client with SSL settings
            self.client = MongoClient(
                self.connection_string,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=10000,
                socketTimeoutMS=30000,
                retryWrites=False,  # CosmosDB doesn't support retryable writes
                w='majority'
                #tlsCAFile=certifi.where()
            )
  
            # Test connection
            self.client.admin.command('ping')
            self.db = self.client[self.db_name]
            
            logger.info(f"✅ Connected to MongoDB database: {self.db_name}")
            return True
            
        except ConnectionFailure as e:
            logger.error(f"❌ MongoDB connection failed: {e}")
            return False
        except Exception as e:
            logger.error(f"❌ Unexpected error connecting to MongoDB: {e}")
            return False
    
    def close(self):
        """Close MongoDB connection"""
        if self.client is not None:
            self.client.close()
            logger.info("MongoDB connection closed")
    
    def get_collection(self, collection_name: str):
        """
        Get collection object
        
        Args:
            collection_name: Name of the collection (e.g., "epic", "vve")
            
        Returns:
            pymongo.collection.Collection object
        """
        if self.db is None:
            raise Exception("Database not connected")
        return self.db[collection_name]
    
    # ============================================================================
    # Index Management
    # ============================================================================
    
    def create_indexes(self, collection_name: str, indexes: List[Dict[str, Any]]) -> bool:
        """
        Create indexes on a collection for query optimization
        
        Args:
            collection_name: Collection name
            indexes: List of index definitions
                [
                    {'keys': [('region', 1), ('environment', 1)], 'unique': False},
                    {'keys': [('release_start_date', 1)], 'unique': False}
                ]
        
        Returns:
            True if successful
        """
        try:
            collection = self.get_collection(collection_name)
            
            for index_def in indexes:
                keys = index_def.get('keys', [])
                unique = index_def.get('unique', False)
                name = index_def.get('name', None)
                sparse = index_def.get('sparse', False)
                
                if not keys:
                    logger.warning(f"Skipping empty index definition")
                    continue
                
                index_name = collection.create_index(
                    keys,
                    unique=unique,
                    name=name,
                    sparse=sparse
                )
                
                logger.info(f"✅ Created index '{index_name}' on {collection_name}")
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to create indexes: {e}")
            return False
    
    def list_indexes(self, collection_name: str) -> List[Dict]:
        """
        List all indexes on a collection
        
        Args:
            collection_name: Collection name
            
        Returns:
            List of index information dictionaries
        """
        try:
            collection = self.get_collection(collection_name)
            indexes = list(collection.list_indexes())
            
            logger.info(f"Found {len(indexes)} indexes on '{collection_name}'")
            return indexes
            
        except Exception as e:
            logger.error(f"Failed to list indexes: {e}")
            return []
    
    def drop_index(self, collection_name: str, index_name: str) -> bool:
        """
        Drop an index from a collection
        
        Args:
            collection_name: Collection name
            index_name: Name of index to drop
            
        Returns:
            True if successful
        """
        try:
            collection = self.get_collection(collection_name)
            collection.drop_index(index_name)
            
            logger.info(f"✅ Dropped index '{index_name}' from {collection_name}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to drop index: {e}")
            return False
    
    # ============================================================================
    # Write Operations (Insert, Update, Delete)
    # ============================================================================
    
    def insert_one(self, collection_name: str, document: Dict) -> Optional[str]:
        """
        Insert a single document
        
        Args:
            collection_name: Collection name
            document: Document to insert
            
        Returns:
            Inserted document ID as string, or None if failed
        """
        try:
            # Add timestamps
            if 'created_at' not in document:
                document['created_at'] = datetime.now()
            if 'updated_at' not in document:
                document['updated_at'] = datetime.now()
            
            collection = self.get_collection(collection_name)
            result = collection.insert_one(document)
            
            logger.info(f"✅ Inserted document into '{collection_name}': {result.inserted_id}")
            return str(result.inserted_id)
            
        except DuplicateKeyError as e:
            logger.error(f"Duplicate key error: {e}")
            return None
        except Exception as e:
            logger.error(f"Failed to insert document: {e}")
            return None
    
    def insert_many(self, collection_name: str, documents: List[Dict], ordered: bool = False) -> Optional[List[str]]:
        """
        Insert multiple documents
        
        Args:
            collection_name: Collection name
            documents: List of documents to insert
            ordered: If True, stop on first error. If False, continue on errors (default: False)
            
        Returns:
            List of inserted document IDs, or None if failed
        """
        try:
            if not documents:
                logger.warning("No documents to insert")
                return []
            
            # Add timestamps to all documents
            now = datetime.now()
            for doc in documents:
                if 'created_at' not in doc:
                    doc['created_at'] = now
                if 'updated_at' not in doc:
                    doc['updated_at'] = now
            
            collection = self.get_collection(collection_name)
            result = collection.insert_many(documents, ordered=ordered)
            
            logger.info(f"✅ Inserted {len(result.inserted_ids)} documents into '{collection_name}'")
            return [str(id) for id in result.inserted_ids]
            
        except Exception as e:
            logger.error(f"Failed to insert documents: {e}")
            return None
    
    def update_one(
        self, 
        collection_name: str, 
        filter_query: Dict, 
        update_data: Dict,
        upsert: bool = False
    ) -> bool:
        """
        Update a single document
        
        Args:
            collection_name: Collection name
            filter_query: Query to find document (e.g., {'region': 'MA', 'environment': 'PROD'})
            update_data: Data to update (will be wrapped in $set automatically)
            upsert: If True, insert if not found (default: False)
            
        Returns:
            True if successful
        """
        try:
            # Add updated_at timestamp
            update_data['updated_at'] = datetime.now()
            
            collection = self.get_collection(collection_name)
            result = collection.update_one(
                filter_query,
                {'$set': update_data},
                upsert=upsert
            )
            
            if result.matched_count > 0:
                logger.info(f"✅ Updated document in '{collection_name}'")
            elif result.upserted_id:
                logger.info(f"✅ Upserted document in '{collection_name}': {result.upserted_id}")
            else:
                logger.warning(f"No document matched filter in '{collection_name}'")
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to update document: {e}")
            return False
    
    def update_many(
        self, 
        collection_name: str, 
        filter_query: Dict, 
        update_data: Dict
    ) -> int:
        """
        Update multiple documents
        
        Args:
            collection_name: Collection name
            filter_query: Query to find documents
            update_data: Data to update (will be wrapped in $set automatically)
            
        Returns:
            Number of documents updated
        """
        try:
            # Add updated_at timestamp
            update_data['updated_at'] = datetime.now()
            
            collection = self.get_collection(collection_name)
            result = collection.update_many(
                filter_query,
                {'$set': update_data}
            )
            
            logger.info(f"✅ Updated {result.modified_count} documents in '{collection_name}'")
            return result.modified_count
            
        except Exception as e:
            logger.error(f"Failed to update documents: {e}")
            return 0
    
    def upsert_many(
        self,
        collection_name: str,
        documents: List[Dict],
        unique_fields: List[str]
    ) -> Dict[str, int]:
        """
        Upsert multiple documents (update if exists, insert if not)
        
        Args:
            collection_name: Collection name
            documents: List of documents
            unique_fields: Fields to use for matching (e.g., ['region', 'environment', 'release_period'])
            
        Returns:
            Dictionary with counts: {'inserted': X, 'updated': Y}
        """
        try:
            inserted_count = 0
            updated_count = 0
            now = datetime.now()
            
            collection = self.get_collection(collection_name)
            
            for doc in documents:
                # Build filter query from unique fields
                filter_query = {field: doc.get(field) for field in unique_fields if field in doc}
                
                if not filter_query:
                    logger.warning(f"Skipping document without unique fields: {doc}")
                    continue
                
                # Add timestamps
                doc['updated_at'] = now
                if 'created_at' not in doc:
                    doc['created_at'] = now
                
                result = collection.update_one(
                    filter_query,
                    {'$set': doc},
                    upsert=True
                )
                
                if result.upserted_id:
                    inserted_count += 1
                elif result.modified_count > 0:
                    updated_count += 1
            
            logger.info(f"✅ Upserted to '{collection_name}': {inserted_count} inserted, {updated_count} updated")
            return {'inserted': inserted_count, 'updated': updated_count}
            
        except Exception as e:
            logger.error(f"Failed to upsert documents: {e}")
            return {'inserted': 0, 'updated': 0}
    
    def delete_one(self, collection_name: str, filter_query: Dict) -> bool:
        """
        Delete a single document
        
        Args:
            collection_name: Collection name
            filter_query: Query to find document to delete
            
        Returns:
            True if document was deleted
        """
        try:
            collection = self.get_collection(collection_name)
            result = collection.delete_one(filter_query)
            
            if result.deleted_count > 0:
                logger.info(f"✅ Deleted document from '{collection_name}'")
                return True
            else:
                logger.warning(f"No document matched filter in '{collection_name}'")
                return False
            
        except Exception as e:
            logger.error(f"Failed to delete document: {e}")
            return False
    
    def delete_many(self, collection_name: str, filter_query: Dict) -> int:
        """
        Delete multiple documents
        
        Args:
            collection_name: Collection name
            filter_query: Query to find documents to delete
            
        Returns:
            Number of documents deleted
        """
        try:
            collection = self.get_collection(collection_name)
            result = collection.delete_many(filter_query)
            
            logger.info(f"✅ Deleted {result.deleted_count} documents from '{collection_name}'")
            return result.deleted_count
            
        except Exception as e:
            logger.error(f"Failed to delete documents: {e}")
            return 0
    
    def replace_all(self, collection_name: str, documents: List[Dict]) -> bool:
        """
        Delete all documents and insert new ones (full refresh)
        
        Args:
            collection_name: Collection name
            documents: New documents to insert
            
        Returns:
            True if successful
        """
        try:
            collection = self.get_collection(collection_name)
            
            # Delete all existing documents
            delete_result = collection.delete_many({})
            logger.info(f"Deleted {delete_result.deleted_count} existing documents from '{collection_name}'")
            
            # Insert new documents if provided
            if documents:
                inserted_ids = self.insert_many(collection_name, documents)
                if inserted_ids:
                    logger.info(f"✅ Replaced all data in '{collection_name}': {len(inserted_ids)} documents")
                    return True
                else:
                    return False
            else:
                logger.info(f"✅ Cleared all data from '{collection_name}'")
                return True
            
        except Exception as e:
            logger.error(f"Failed to replace all documents: {e}")
            return False
    
    # ============================================================================
    # Read Operations (Query, Find, Aggregate)
    # ============================================================================
    
    def find_one(
        self, 
        collection_name: str, 
        filter_query: Dict,
        projection: Optional[Dict] = None
    ) -> Optional[Dict]:
        """
        Find a single document
        
        Args:
            collection_name: Collection name
            filter_query: Query to find document
            projection: Fields to include/exclude (e.g., {'_id': 0, 'region': 1})
            
        Returns:
            Document dictionary or None if not found
        """
        try:
            collection = self.get_collection(collection_name)
            result = collection.find_one(filter_query, projection)
            
            if result:
                logger.debug(f"Found document in '{collection_name}'")
            else:
                logger.debug(f"No document found in '{collection_name}'")
            
            return result
            
        except Exception as e:
            logger.error(f"Failed to find document: {e}")
            return None
    
    def find_many(
        self,
        collection_name: str,
        filter_query: Optional[Dict] = None,
        projection: Optional[Dict] = None,
        sort: Optional[List[tuple]] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None
    ) -> List[Dict]:
        """
        Find multiple documents
        
        Args:
            collection_name: Collection name
            filter_query: Query to filter documents (None = all documents)
            projection: Fields to include/exclude
            sort: Sort order as list of tuples [('field', 1)] for ascending, -1 for descending
            limit: Maximum number of documents to return
            skip: Number of documents to skip (for pagination)
            
        Returns:
            List of document dictionaries
        """
        try:
            if filter_query is None:
                filter_query = {}
            
            collection = self.get_collection(collection_name)
            cursor = collection.find(filter_query, projection)
            
            if sort:
                cursor = cursor.sort(sort)
            if skip:
                cursor = cursor.skip(skip)
            if limit:
                cursor = cursor.limit(limit)
            
            results = list(cursor)
            logger.info(f"Found {len(results)} documents in '{collection_name}'")
            
            return results
            
        except Exception as e:
            logger.error(f"Failed to find documents: {e}")
            return []
    
    def count_documents(
        self,
        collection_name: str,
        filter_query: Optional[Dict] = None
    ) -> int:
        """
        Count documents matching a query
        
        Args:
            collection_name: Collection name
            filter_query: Query to filter documents (None = count all)
            
        Returns:
            Number of matching documents
        """
        try:
            if filter_query is None:
                filter_query = {}
            
            collection = self.get_collection(collection_name)
            count = collection.count_documents(filter_query)
            
            logger.info(f"Count in '{collection_name}': {count} documents")
            return count
            
        except Exception as e:
            logger.error(f"Failed to count documents: {e}")
            return 0
    
    def distinct(
        self,
        collection_name: str,
        field: str,
        filter_query: Optional[Dict] = None
    ) -> List[Any]:
        """
        Get distinct values for a field
        
        Args:
            collection_name: Collection name
            field: Field name to get distinct values from
            filter_query: Optional filter query
            
        Returns:
            List of distinct values
        """
        try:
            if filter_query is None:
                filter_query = {}
            
            collection = self.get_collection(collection_name)
            values = collection.distinct(field, filter_query)
            
            logger.info(f"Found {len(values)} distinct values for '{field}' in '{collection_name}'")
            return values
            
        except Exception as e:
            logger.error(f"Failed to get distinct values: {e}")
            return []
    
    def aggregate(
        self,
        collection_name: str,
        pipeline: List[Dict]
    ) -> List[Dict]:
        """
        Run aggregation pipeline
        
        Args:
            collection_name: Collection name
            pipeline: Aggregation pipeline stages
                [
                    {'$match': {'region': 'MA'}},
                    {'$group': {'_id': '$environment', 'count': {'$sum': 1}}},
                    {'$sort': {'count': -1}}
                ]
            
        Returns:
            List of aggregation results
        """
        try:
            collection = self.get_collection(collection_name)
            results = list(collection.aggregate(pipeline))
            
            logger.info(f"Aggregation returned {len(results)} results from '{collection_name}'")
            return results
            
        except Exception as e:
            logger.error(f"Failed to run aggregation: {e}")
            return []
    
    # ============================================================================
    # Utility Methods
    # ============================================================================
    
    def collection_exists(self, collection_name: str) -> bool:
        """
        Check if a collection exists
        
        Args:
            collection_name: Collection name
            
        Returns:
            True if collection exists
        """
        try:
            return collection_name in self.db.list_collection_names()
        except Exception as e:
            logger.error(f"Failed to check collection existence: {e}")
            return False
    
    def drop_collection(self, collection_name: str) -> bool:
        """
        Drop (delete) an entire collection
        
        Args:
            collection_name: Collection name to drop
            
        Returns:
            True if successful
        """
        try:
            collection = self.get_collection(collection_name)
            collection.drop()
            
            logger.warning(f"⚠️  Dropped collection '{collection_name}'")
            return True
            
        except Exception as e:
            logger.error(f"Failed to drop collection: {e}")
            return False
    
    def get_collection_stats(self, collection_name: str) -> Optional[Dict]:
        """
        Get collection statistics
        
        Args:
            collection_name: Collection name
            
        Returns:
            Dictionary with stats (count, size, indexes, etc.)
        """
        try:
            stats = self.db.command('collStats', collection_name)
            
            summary = {
                'collection': collection_name,
                'count': stats.get('count', 0),
                'size_bytes': stats.get('size', 0),
                'avg_doc_size': stats.get('avgObjSize', 0),
                'storage_size': stats.get('storageSize', 0),
                'index_count': stats.get('nindexes', 0),
                'total_index_size': stats.get('totalIndexSize', 0)
            }
            
            logger.info(f"Stats for '{collection_name}': {summary['count']} docs, {summary['size_bytes']} bytes")
            return summary
            
        except Exception as e:
            logger.error(f"Failed to get collection stats: {e}")
            return None
    
    def health_check(self) -> bool:
        """
        Check MongoDB connection health
        
        Returns:
            True if connection is healthy
        """
        try:
            self.client.admin.command('ping')
            logger.info("✅ MongoDB health check: OK")
            return True
        except Exception as e:
            logger.error(f"❌ MongoDB health check failed: {e}")
            return False


if __name__ == '__main__':
    pass
    
