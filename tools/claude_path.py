"""Affiche le chemin de Claude Code s'il est installé (utilisé par install.bat)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import llm  # noqa: E402

print(llm.claude_path() or "")
