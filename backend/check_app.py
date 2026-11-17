import sys
import os

sys.path.insert(0, os.path.abspath("."))

from app.main import app
print("FastAPI App Loaded Successfully!", app.title)
