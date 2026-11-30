"""Local bindings for the supplied CTP SDK. No connection is started on import."""
import os
from pathlib import Path

_dll_directory = os.add_dll_directory(str(Path(__file__).resolve().parent)) if os.name == "nt" else None
