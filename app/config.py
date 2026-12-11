import os 
from app._getConfig import setProcessEnvironment


class Config:

    remote = False
    if remote:
        ENV = setProcessEnvironment() 
        
        FAST_SECRET_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.fastSecret", "")
        FLASK_SECRET_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.flaskSecret", "")
        JIRA_TOKEN = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.jira.api.key", "")
        AZURE_COSMOS_STRING = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mongodb.connString","")
        AZURE_BLOB_STRING = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.storage.connString", "")
        SEARCH_ENDPOINT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.searchEndpoint", "")
        SEARCH_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.aisearch.api.key", "")
        AZURE_OPENAI_ENDPOINT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.completionsEndpoint", "")
        AZURE_OPENAI_API_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.openai.api.key", "")


        AZURE_WHISPER_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.whisper.key", "")
        AZURE_WHISPER_ENDPOINT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.whisperEndpoint", "")
        AZURE_SPEECHTOTEXT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sttEndpoint","")
        AZURE_TEXTTOSPEECH = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ttsEndpoint","")
        AZURE_SPEECH_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.aispeech.key","")
        
        ORACLE_DB_USERNAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.username","")
        ORACLE_DB_PASSWORD=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.password","")
        ORACLE_DB_HOST=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.host","")
        ORACLE_DB_PORT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.port","")
        ORACLE_DB_SERVICENAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.serviceName","")

        # EPDM 
        EPDM_USERNAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.username", "")
        EPDM_PASSWORD = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.password", "")
        EPDM_DATABASE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.database", "")
        EPDM_SERVER = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.server", "")

        EPDM_USERNAME_sitpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.username.sitpdm", "")
        EPDM_PASSWORD_sitpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.password.sitpdm", "")
        EPDM_DATABASE_sitpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.database.sitpdm", "")
        EPDM_SERVER_sitpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.server.sitpdm", "")
 
        EPDM_USERNAME_uatpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.username.uatpdm", "")
        EPDM_PASSWORD_uatpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.password.uatpdm", "")
        EPDM_DATABASE_uatpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.database.uatpdm", "")
        EPDM_SERVER_uatpdm = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.server.uatpdm", "")
 
        EPDM_USERNAME_sitpds = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.username.sitpds", "")
        EPDM_PASSWORD_sitpds = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.password.sitpds", "")
        EPDM_DATABASE_sitpds = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.database.sitpds", "")
        EPDM_SERVER_sitpds = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.epdm.server.sitpds", "")


        # SharePoint
        SHAREPOINT_CLIENTID = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sharepoint.clientid", "")
        SHAREPOINT_THUMBPRINT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sharepoint.thumbprint", "")
        SHAREPOINT_TENANTID = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sharepoint.tenantId", "")
        SHAREPOINT_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sharepoint.privatekey", "")
        SHAREPOINT_CERT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.sharepoint.cert", "")

        # NEW
        ORMB_ZQ_USERNAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.zq.username", "")
        ORMB_ZQ_PASSWORD = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.zq.password", "")
        ORMB_MQV_BASICURL = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.mqv.basicurl", "")
        ORMB_MQV_BASICURL_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.mqv.basicurl.perf", "")
        ORACLE_USER = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.username", "")
        ORACLE_PASS = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.password", "")
        HOSTNAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.hostname", "")
        SERVICENAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.servicename", "")
        ORACLE_USER_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.username.perf", "")
        ORACLE_PASS_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.password.perf", "")
        HOSTNAME_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.hostname.perf", "")
        SERVICENAME_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.oracle.servicename.perf", "")
        DI_USER = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.username", "")
        DI_PASS = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.password", "")
        ENVLBL = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.envlbl", "")
        DI_USER_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.username.perf", "")
        DI_PASS_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.password.perf", "")
        ENVLBL_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.envlbl.perf", "")

        DI_API_URL = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.api.url", "")
        DI_API_URL_PERF = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.api.url.perf", "")
        DI_SUMMARYVSDETAILFLG = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.summaryvsdetailflg", "")
        DI_PYMTTNDRDTLFLG = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.pymttndrdtlflg", "")
        DI_MEMBERSHIPACTIVITYDTLFLG = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.membershipactivitydtlflg", "")
        DI_ADJDTLFLG = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.adjdtlflg", "")
        DI_VWCOVPERIODVSINVPERIODS = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.vwcovperiodvsinvperiods", "")
        DI_CONTENT_TYPE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.content_type", "")
        DI_REQUESTORTRANSACTIONID = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.requestortransactionid", "")
        DI_REQUESTINGAPPLICATIONIDTYPE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.requestingapplicationidtype", "")
        DI_REQUESTINGAPPLICATIONID = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.requestingapplicationid", "")
        DI_REQUESTINGAPPLICATIONNAME = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.requestingapplicationname", "")
        DI_ENVCODE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.di.envcode", "")

        # NexusOS
        APG_CLIENT_ID =  os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.apgee.client.id", "")
        APG_CLIENT_SECRET =  os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.apgee.client.secret", "")
        APIGEE_TOKEN_URL = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.apgee.token.url", "")
        APIGEE_DOMAIN = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.apgee.domain", "")

        # Stats
        APP_STATS_API_KEY = os.environ.get(f"host.{ENV}-aiportal-bff-1.aisvc.aksnp.azure.kp.org.apikey.statistics.key", "")
        APP_STATS_URL = os.environ.get(f"host.{ENV}-aiportal-bff-1.aisvc.aksnp.azure.kp.org.apikey.statistics.url", "")

        # Nexus Completions
        APP_NEXUS_COMPLETIONS_URL = os.environ.get(f"host.{ENV}-aiportal-bff-1.aisvc.aksnp.azure.kp.org.apikey.nexus.completions.url", "")

        # ORMB DB
        ORMB_DB_USER =os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.username", "")
        ORMB_DB_PASSWORD=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.password", "")
        ORMB_HOSTNAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.hostname", "")
        ORMB_SERVICENAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.servicename", "")
        ORMB_DB_USER_PERF =os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.username.perf", "")
        ORMB_DB_PASSWORD_PERF=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.password.perf", "")
        ORMB_HOSTNAME_PERF=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.hostname.perf", "")
        ORMB_SERVICENAME_PERF=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ormb.db.servicename.perf", "")

        # ODS DB
        ODS_USER =os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ods.db.username", "")
        ODS_PASSWORD=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ods.db.password", "")
        ODS_HOSTNAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ods.db.hostname", "")
        ODS_SERVICENAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.ods.db.servicename", "")
        
        # Member Inquiry SOAP API Configs
        MEMBER_INQUIRY_ENV_CODE=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.member.inquiry.env.code", "")
        MEMBER_INQUIRY_API_URL=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.member.inquiry.api.url", "")

        # QTEST 
        QTEST_API_TOKEN = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.qtest.token", "")
        

        #NPS
        NPSDB2_DATABASE=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.database","")
        NPSDB2_HOSTNAME=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.hostname","")
        NPSDB2_PROTOCOL=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.protocol","")
        NPSDB2_PORT=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.port","")
        NPSDB2_ID=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.id","")
        NPSDB2_SECRET=os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.db2.secret","")


        # MBE (Medicare Companion – Oracle member DB)
        MBE_DB_USER = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mbe.db.user", "")
        MBE_DB_PW = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mbe.db.password", "")
        MBE_DB_HOST = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mbe.db.host", "")
        MBE_DB_PORT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mbe.db.port", "")
        MBE_DB_SERVICE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mbe.db.service", "")


        # Troubleshooting360 MCP client certificates (base64-encoded)
        MCP_TRUSTSTORE = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mcp.truststore", "")
        MCP_CLIENT_CERT = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mcp.client.cert", "")
        MCP_CLIENT_KEY = os.environ.get(f"host.{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org.mcp.client.key", "")

        
    else:
        with open("_config/config.properties", 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    key, value = line.split('=', 1)
                    os.environ[key.strip()] = value.strip()



        FAST_SECRET_KEY = os.environ.get("FAST_SECRET_KEY", "")
        JIRA_TOKEN = os.environ.get("JIRA_TOKEN", "")
        AZURE_COSMOS_STRING = os.environ.get("AZURE_COSMOS_STRING","")
        AZURE_BLOB_STRING = os.environ.get("AZURE_BLOB_STRING", "")
        SEARCH_ENDPOINT = os.environ.get("SEARCH_ENDPOINT", "")
        SEARCH_KEY = os.environ.get("SEARCH_KEY", "")
        AZURE_OPENAI_ENDPOINT = os.environ.get("AZURE_OPENAI_ENDPOINT_UAT", "")
        AZURE_OPENAI_API_KEY = os.environ.get("AZURE_OPENAI_API_KEY_UAT", "")

        AZURE_WHISPER_KEY = os.environ.get("WHISPER_KEY", "")
        AZURE_WHISPER_ENDPOINT = os.environ.get("WHISPER", "")

        AZURE_SPEECHTOTEXT = os.environ.get("SPEECH","")
        AZURE_TEXTTOSPEECH = os.environ.get("ttsEndpoint","")
        AZURE_SPEECH_KEY = os.environ.get("SPEECH","")

        ORACLE_DB_USERNAME = os.environ.get("ORACLE_DB_USERNAME","")
        ORACLE_DB_PASSWORD = os.environ.get("ORACLE_DB_PASSWORD","")
        ORACLE_DB_HOST = os.environ.get("ORACLE_DB_HOST","")
        ORACLE_DB_PORT = os.environ.get("RACLE_DB_PORT","")
        ORACLE_DB_SERVICENAME = os.environ.get("ORACLE_DB_SERVICENAME","")


        EPDM_USERNAME = os.environ.get("EPDM_USERNAME", "")
        EPDM_PASSWORD = os.environ.get("EPDM_PASSWORD", "")
        EPDM_DATABASE = os.environ.get("EPDM_DATABASE", "")
        EPDM_SERVER = os.environ.get("EPDM_SERVER", "")

        EPDM_USERNAME_sitpdm = os.environ.get("EPDM_USERNAME_sitpdm", "")
        EPDM_PASSWORD_sitpdm = os.environ.get("EPDM_PASSWORD_sitpdm", "")
        EPDM_DATABASE_sitpdm = os.environ.get("EPDM_DATABASE_sitpdm", "")
        EPDM_SERVER_sitpdm = os.environ.get("EPDM_SERVER_sitpdm", "")

        EPDM_USERNAME_uatpdm = os.environ.get("EPDM_USERNAME_uatpdm", "")
        EPDM_PASSWORD_uatpdm = os.environ.get("EPDM_PASSWORD_uatpdm", "")
        EPDM_DATABASE_uatpdm = os.environ.get("EPDM_DATABASE_uatpdm", "")
        EPDM_SERVER_uatpdm = os.environ.get("EPDM_SERVER_uatpdm", "")

        EPDM_USERNAME_sitpds = os.environ.get("EPDM_USERNAME_sitpds", "")
        EPDM_PASSWORD_sitpds = os.environ.get("EPDM_PASSWORD_sitpds", "")
        EPDM_DATABASE_sitpds = os.environ.get("EPDM_DATABASE_sitpds", "")
        EPDM_SERVER_sitpds = os.environ.get("EPDM_SERVER_sitpds", "")
        
        SHAREPOINT_CLIENTID = os.environ.get("SHAREPOINT_CLIENTID", "")
        SHAREPOINT_THUMBPRINT = os.environ.get("SHAREPOINT_THUMBPRINT", "")
        SHAREPOINT_TENANTID = os.environ.get("SHAREPOINT_TENANTID", "")
        SHAREPOINT_KEY = os.environ.get("SHAREPOINT_KEY", "")
        SHAREPOINT_CERT = os.environ.get("SHAREPOINT_CERT", "")

        APG_CLIENT_ID =  os.environ.get("APG_CLIENT_ID", "")
        APG_CLIENT_SECRET =  os.environ.get("APG_CLIENT_SECRET", "")

        # NEW
        ORMB_ZQ_USERNAME = os.environ.get("ORMB_ZQ_USERNAME", "")
        ORMB_ZQ_PASSWORD = os.environ.get("ORMB_ZQ_PASSWORD", "")
        ORMB_MQV_BASICURL = os.environ.get("ORMB_MQV_BASICURL")
        ORMB_MQV_BASICURL_PERF = os.environ.get("ORMB_MQV_BASICURL_PERF", "")
        ORACLE_USER = os.environ.get("ORACLE_USER", "")
        ORACLE_PASS = os.environ.get("ORACLE_PASS", "")
        HOSTNAME = os.environ.get("HOSTNAME", "")
        SERVICENAME = os.environ.get("SERVICENAME", "")
        ORACLE_USER_PERF = os.environ.get("ORACLE_USER_PERF", "")
        ORACLE_PASS_PERF = os.environ.get("ORACLE_PASS_PERF", "")
        HOSTNAME_PERF = os.environ.get("HOSTNAME_PERF", "")
        SERVICENAME_PERF = os.environ.get("SERVICENAME_PERF", "")
        DI_USER = os.environ.get("DI_USER", "")
        DI_PASS = os.environ.get("DI_PASS", "")
        ENVLBL = os.environ.get("ENVLBL", "")
        DI_USER_PERF = os.environ.get("DI_USER_PERF", "")
        DI_PASS_PERF = os.environ.get("DI_PASS_PERF", "")
        ENVLBL_PERF = os.environ.get("ENVLBL_PERF", "")

        APG_CLIENT_ID =  os.environ.get("APG_CLIENT_ID", "")
        APG_CLIENT_SECRET =  os.environ.get("APG_CLIENT_SECRET", "")
        APIGEE_TOKEN_URL = os.environ.get("APIGEE_TOKEN_URL", "")
        APIGEE_DOMAIN = os.environ.get("APIGEE_DOMAIN", "")
        QTEST_API_TOKEN = os.environ.get("QTEST_API_TOKEN", "") 

        DI_USER = os.environ.get("DI_USER", "")
        DI_PASS = os.environ.get("DI_PASS", "")
        ENVLBL = os.environ.get("ENVLBL", "")
        DI_API_URL = os.environ.get("DI_API_URL", "")
        DI_API_URL_PERF = os.environ.get("DI_API_URL_PERF", "")
        DI_SUMMARYVSDETAILFLG = os.environ.get("DI_SUMMARYVSDETAILFLG", "")
        DI_PYMTTNDRDTLFLG = os.environ.get("DI_PYMTTNDRDTLFLG", "")
        DI_MEMBERSHIPACTIVITYDTLFLG = os.environ.get("DI_MEMBERSHIPACTIVITYDTLFLG", "")
        DI_ADJDTLFLG = os.environ.get("DI_ADJDTLFLG", "")
        DI_VWCOVPERIODVSINVPERIODS = os.environ.get("DI_VWCOVPERIODVSINVPERIODS", "")
        DI_CONTENT_TYPE = os.environ.get("DI_CONTENT_TYPE", "")
        DI_REQUESTORTRANSACTIONID = os.environ.get("DI_REQUESTORTRANSACTIONID", "")
        DI_REQUESTINGAPPLICATIONIDTYPE = os.environ.get("DI_REQUESTINGAPPLICATIONIDTYPE", "")
        DI_REQUESTINGAPPLICATIONID = os.environ.get("DI_REQUESTINGAPPLICATIONID", "")
        DI_REQUESTINGAPPLICATIONNAME = os.environ.get("DI_REQUESTINGAPPLICATIONNAME", "")
        DI_ENVCODE = os.environ.get("DI_ENVCODE", "")
        MBE_DB_USER = os.environ.get("MBE_DB_USER", "")
        MBE_DB_PW = os.environ.get("MBE_DB_PW", "")
        MBE_DB_HOST = os.environ.get("MBE_DB_HOST", "")
        MBE_DB_PORT = os.environ.get("MBE_DB_PORT", "")
        MBE_DB_SERVICE = os.environ.get("MBE_DB_SERVICE", "")

        APP_STATS_API_KEY = os.environ.get("APP_STATS_API_KEY", "")
        APP_STATS_URL = os.environ.get("APP_STATS_URL", "https://dev-aiportal-web-2.aisvc.aksnp.azure.kp.org/api/statistics")

        APP_NEXUS_COMPLETIONS_URL = os.environ.get("APP_NEXUS_COMPLETIONS_URL", "")

        ORMB_DB_USER =os.environ.get("ORMB_DB_USER", "")
        ORMB_DB_PASSWORD=os.environ.get("ORMB_DB_PASSWORD", "")
        ORMB_HOSTNAME=os.environ.get("ORMB_HOSTNAME", "")
        ORMB_SERVICENAME=os.environ.get("ORMB_SERVICENAME", "")
        ORMB_DB_USER_PERF =os.environ.get("ORMB_DB_USER_PERF", "")
        ORMB_DB_PASSWORD_PERF=os.environ.get("ORMB_DB_PASSWORD_PERF", "")
        ORMB_HOSTNAME_PERF=os.environ.get("ORMB_HOSTNAME_PERF", "")
        ORMB_SERVICENAME_PERF=os.environ.get("ORMB_SERVICENAME_PERF", "")

        # Member Inquiry SOAP API Configs
        MEMBER_INQUIRY_ENV_CODE=os.environ.get("MEMBER_INQUIRY_ENV_CODE", "")
        MEMBER_INQUIRY_API_URL=os.environ.get("MEMBER_INQUIRY_API_URL", "")
        

        NPSDB2_DATABASE=os.environ.get(f"NPSDB2_DATABASE","")
        NPSDB2_HOSTNAME=os.environ.get(f"NPSDB2_HOSTNAME","")
        NPSDB2_PROTOCOL=os.environ.get(f"NPSDB2_PROTOCOL","")
        NPSDB2_PORT=os.environ.get(f"NPSDB2_PORT","")
        NPSDB2_ID=os.environ.get(f"NPSDB2_ID","")
        NPSDB2_SECRET=os.environ.get(f"NPSDB2_SECRET","")

        ODS_USER =os.environ.get("ODS_USER", "")
        ODS_PASSWORD=os.environ.get("ODS_PASS", "")
        ODS_HOSTNAME=os.environ.get("ODS_HOSTNAME", "")
        ODS_SERVICENAME=os.environ.get("ODS_SERVICENAME", "")         

        CMAT_API_URL = os.environ.get(
            "CMAT_API_URL",
            "",
        )

        CMAT_API_TOKEN = os.environ.get(
            "CMAT_API_TOKEN",
            "",
        )

        CMAT_SERVICE_NUID = os.environ.get(
            "CMAT_SERVICE_NUID",
            "",
        )

        CMAT_SERVICE_SESSION_ID = os.environ.get(
            "CMAT_SERVICE_SESSION_ID",
            "",
        )
    # COMMON 
    DEPLOYMENT_NAME_GEN = os.environ.get("DEPLOYMENT_NAME_GEN", "gpt-4o-aisvc")
    DEPLOYMENT_NAME_EMBED = os.environ.get("DEPLOYMENT_NAME_EMBED", "text-embedding-ada-002-aisvc")
    AZURE_OPENAI_API_VERSION = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-08-01-preview")
    COSMOS_DB_NAME = os.environ.get("COSMOS_DB_NAME", "hptsapis")
    CONTAINER_NAME = os.environ.get("CONTAINER_NAME", "hptsapis")
    JIRA_BASE_URL = os.environ.get("JIRA_BASE_URL", "https://jira-aes.kp.org/rest/api/latest")
    QTEST_URL = os.environ.get("QTEST_URL", "https://qtest.appl.kp.org")
    QTEST_PROJECT_ID = os.environ.get('QTEST_PROJECT_ID', '484')
    SHAREPOINT_SITE_URL = os.environ.get("SHAREPOINT_SITE_URL", "https://sp-cloud.kp.org/sites/FoundationSystems-ITMembership")
    FS_CONTAINER_NAME = os.environ.get("FS_CONTAINER_NAME", "hptsais-foundation-systems")
    MONGODB_DB_NAME = os.environ.get("MONGODB_DB_NAME", "team-kpif-ma-db")
    MONGODB_COLLECTION_NAME = os.environ.get("MONGODB_COLLECTION_NAME", "user_collection")

    # Troubleshooting360 MCP client
    MCP_SERVER_URL = os.environ.get("MCP_SERVER_URL", "https://mp-dev2.appl.kp.org:3001/sse")
    MCP_ENV_OVERRIDE = os.environ.get("MCP_ENV_OVERRIDE", "dev")

    # GitHub Enterprise (CI/CD Assistant)
    GITHUB_ENTERPRISE_URL = os.environ.get("GITHUB_ENTERPRISE_URL", "https://github.kp.org/api/v3")
    DEPLOYMENT_NAME_O3 = os.environ.get("DEPLOYMENT_NAME_O3",  "o3-aisvc")
    BUGTRACK_TOKEN = os.environ.get("BUGTRACK_TOKEN", "")
    BUGTRACK_BASE_URL = os.environ.get("BUGTRACK_BASE_URL", "https://bugtrack.appsec.kp.org/rest/api/latest")
    
