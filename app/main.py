
import uvicorn
from app._appcourse import create_app

def runfast():
    app = create_app()
    uvicorn.run(app, host='0.0.0.0', port=8000)

def runflask():
    app = create_app()
    app.run(host="0.0.0.0", port=5000, debug=True)

if __name__ == "__main__":
    runfast()