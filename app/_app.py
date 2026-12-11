import os
from flask import Flask
from app.config import Config
from app.services.db_service import DBService
from app.services.storage_service import StorageService

def create_app():
    app = Flask(__name__)
    #app.config["SECRET_KEY"] = "SUPER_SECRET_KEY"

    app.config.from_object(Config)

    flask_secret = app.config.get("SECRET_KEY")
    cosmos_conn_str = app.config.get("AZURE_COSMOS_STRING")
    db_name = app.config.get("COSMOS_DB_NAME")

    storage_conn_str = app.config.get("AZURE_BLOB_STRING")
    container_name = app.config.get("CONTAINER_NAME")

    app.db_service = DBService(conn_str=cosmos_conn_str, db_name=db_name)
    app.storage_service = StorageService(conn_str=storage_conn_str, container_name=container_name)

    # 1) Register your Auth blueprint
    from app.auth.routes import auth_bp
    app.register_blueprint(auth_bp, url_prefix="/auth")

    # 2) Register your agents blueprint
    #from app.agents.doc_agent import docs_bp
    #app.register_blueprint(docs_bp, url_prefix="/agents")

    # 3) Register your agents blueprint
    #from app.routes.testdata import testdata_bp
    #app.register_blueprint(testdata_bp, url_prefix="/routes")

  
    return app