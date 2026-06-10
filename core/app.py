import os
import sys
import logging
import threading
import time
import webbrowser
from pathlib import Path

# Fix relative imports
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from flask import Flask, send_from_directory
from core.routes.api import api_bp

# Configure native logging
log_file = project_root / 'clarity.log'
logging.basicConfig(
    filename=str(log_file),
    level=logging.DEBUG,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

logger = logging.getLogger('clarity')
logger.info('Starting Clarity++ Server')

base_dir = Path(__file__).resolve().parent
app_dir = project_root / "app"

app = Flask(__name__, static_folder=str(app_dir), static_url_path="")
app.register_blueprint(api_bp)

@app.route("/")
def index():
    return app.send_static_file("index.html")

@app.route("/<path:path>")
def serve_static(path):
    if os.path.exists(app_dir / path):
        return send_from_directory(app_dir, path)
    return app.send_static_file("index.html")

def open_browser():
    """Wait briefly and open the default web browser."""
    time.sleep(1.5)  # Wait for Flask to bind the port
    try:
        webbrowser.open("http://localhost:5000")
        logger.info("Browser opened at http://localhost:5000")
    except Exception as e:
        logger.error(f"Failed to open browser: {e}")

if __name__ == "__main__":
    try:
        # Launch browser in a background thread just before starting the server
        threading.Thread(target=open_browser, daemon=True).start()
        app.run(host="0.0.0.0", port=5000, debug=False) # Use debug=False with auto-open to avoid double tabs
    except Exception as e:
        logger.exception("Failed to start Flask app")
