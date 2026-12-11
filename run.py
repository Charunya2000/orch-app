# run
import uvicorn
from app._appcourse import create_app
import os
# NEW 
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")

def runfast():
    app = create_app()
    port = int(os.environ.get('PORT', 8080))
    uvicorn.run(app, host='0.0.0.0', port=port)

if __name__ == "__main__":
    runfast()
