from pymongo import MongoClient
from pymongo.collection import Collection

import certifi

class DBService:
    def __init__(self, conn_str: str, db_name: str):
        self.client = MongoClient(conn_str)
        self.db = self.client[db_name]

    def get_user_collection(self, user_coll: str = "user") -> Collection:
        return self.db[user_coll]

    def get_history_collection(self, history_coll="history"):
        return self.db[history_coll]
    
    def get_store_collection(self, store_coll="store"):
        return self.db[store_coll]
    


class SearchService:
    pass 




class StorageService:
    pass 



class OpenAiService:
    pass 
