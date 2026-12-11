from fastapi import FastAPI
from app.config import Config

def create_app():
    
    app = FastAPI(title="AI Assistances", version="1.0.0")
    app.state.config = Config()
    

    # ── ROM response sanitizer (all ROM middleware) ──
    from app.ROM.middleware import ROMResponseSanitizer
    app.add_middleware(ROMResponseSanitizer)

    # Server Routes
    from app.server.routes import server_router
    app.include_router(server_router) 

    # Case360 (import)
    from app.case360_._router import main_router
    from app.case360_.mongo_router import mongo_router
    from app.case360_.chatlogger import chat_logger_router
    from app.case360_.epds_router import epds_router
    # CASE360 (include)
    app.include_router(main_router, prefix="/api/case360", tags=["Case 360"])
    app.include_router(mongo_router, prefix="/api/case360", tags=["mongo collection creator"])
    app.include_router(chat_logger_router, prefix="/api/case360", tags=["Chat Audit Log"])
    app.include_router(epds_router, prefix="/api/case360", tags=["EPDS"])
    
    # DMSS (import)
    from app.dmss.process_documents import excel_api
    from app.dmss.rag_router import rag_api
    from app.dmss.export_excel_router import export_excel_api
    from app.dmss.rag_workflow_router import rag_workflow_api
    # DMSS (include)
    app.include_router(excel_api, prefix="/api/dmss", tags=["DMSS"])
    app.include_router(rag_api, prefix="/api/dmss", tags=["DMSS"])
    app.include_router(export_excel_api, prefix="/api/dmss", tags=["DMSS"])
    app.include_router(rag_workflow_api, prefix="/api/dmss", tags=["DMSS"])

    # ROM (import)
    from app.ROM.rom_api_update import rom_router
    # ROM (include)
    app.include_router(rom_router, prefix="/api/rom", tags=["ROM V1"])

    # QTEST 
    from app.ets.qtest.qtest_api import qtest_router
    app.include_router(qtest_router, prefix="/api/qtest", tags=["QTEST query"]) 

    # # QTEST V2 (MongoDB-backed)
    # from app.ets.qtestv2.qtestv2_api import qtestv2_router
    # app.include_router(qtestv2_router, prefix="/api/qtestv2", tags=["QTEST v2 (MongoDB)"])

    # # QTEST V2 MCP (intelligent search via MCP + LLM)
    # from app.ets.qtestv2.mcp_client import qtest_mcp_router
    # app.include_router(qtest_mcp_router, prefix="/api/qtestv2/mcp", tags=["QTEST v2 MCP"])

    # PST
    from app.pts.pts_api import pts_router
    app.include_router(pts_router, prefix="/api/pts", tags=["PTS query"])

    # Testdata
    from app.testdata_hppdm.datagen_v3 import gendata_router as datagen_v3
    app.include_router(datagen_v3, prefix="/api/v3/hppdm", tags=["HPPDM Test Data v3"])
    # File Format Converter
    from app.testdata_hppdm.format_converter import format_router
    app.include_router(format_router, prefix="/api/v3/hppdm", tags=["HPPDM File Format Converter"])
    
    from app.testdata_hppdm.sql_query import gendata_router as sql_query_api
    app.include_router(sql_query_api, prefix="/api", tags=["HPPDM SQL Query"])

    from app.testdata_hppdm.blob_upload_api import router as blob_router
    app.include_router(blob_router, prefix="/api", tags=["Blob Storage"])

    #Foundation Systems Automation
    from app.foundation_systems.automation_api import fs_automation_router
    app.include_router(fs_automation_router, prefix="/api/fsautomation", tags=["Foundation Systems Automation"])

    # Test ENV Tracker 
    from app.envstracker.api import envtracker_router
    app.include_router(envtracker_router, prefix="/api/envtracker", tags=["Test Env Tracker"])
    # Environment Tracker MCP Server Client
    from app.envstracker.mcp_client import mcp_envtracker_router
    app.include_router(mcp_envtracker_router,  prefix="/api/envtracker", tags=["MCP Test Env Tracker"])

    from app.npsdb2.db2_route import db2_router ##added for NPS IBM DB2 
    app.include_router(db2_router, prefix="/api/db2", tags=["NPS IBM DB2"])

    # Medicare Companion
    from app.MedicareCompanion.router import medicare_router
    app.include_router(medicare_router, prefix="/api/medicare", tags=["Medicare Companion"])

    # # QTEST Ingestion (production pipeline)
    # from app.ets.qtest_ingest import ingest_router
    # app.include_router(ingest_router, prefix="/api/qtest-ingest", tags=["QTEST Ingestion"])

    # QTEST Search (testcase-first backend search)
    from app.ets.qtest_search import search_router
    app.include_router(search_router, prefix="/api/qtest-search", tags=["QTEST Search"])

    # ETS Doc Uploads (Excel ingestion and chunking)
    from app.ets.doc_uploads import doc_uploads_router
    app.include_router(doc_uploads_router, prefix="/api/ets", tags=["ETS Doc Uploads"])

    # JIRA RCA Search
    from app.ets.jira_search import rca_router
    app.include_router(rca_router, prefix="/api/jira-search", tags=["JIRA RCA Search"])

    # CASA Test Data Generator
    from app.CASA.router import casa_testdata_router
    app.include_router(casa_testdata_router, prefix="/api", tags=["CASA Test Data"])

    # WLS Experiment (timestamp-writer, Aug 10-12 2026)
    from app.wls.router import wls_router
    app.include_router(wls_router, prefix="/api/wls", tags=["WLS Experiment"])

        # CMAT
    from app.cmat.router import cmat_router

    app.include_router(
        cmat_router,
        prefix="/api/cmat",
        tags=["CMAT"],
    )
    return app

#app = create_app()
