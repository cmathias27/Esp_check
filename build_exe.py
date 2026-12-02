#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Script de build pour produire PCBTesteur.exe autonome (Windows).
Usage : python build_exe.py
Nécessite : pyinstaller (pip install pyinstaller)
"""

import os
import sys
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(HERE, "pcb_testeur.py")
DIST = os.path.join(HERE, "dist")


def main():
    if not os.path.isfile(MAIN):
        print(f"ERREUR : {MAIN} introuvable")
        sys.exit(1)

    # Vérifier PyInstaller
    try:
        import PyInstaller  # noqa
    except ImportError:
        print("PyInstaller non installé. Installation...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=PCBTesteur",
        "--onefile",
        "--windowed",
        "--clean",
        MAIN,
    ]

    print("Lancement du build PyInstaller...")
    print(" ".join(cmd))
    subprocess.check_call(cmd)

    exe_path = os.path.join(DIST, "PCBTesteur.exe")
    if os.path.isfile(exe_path):
        print(f"\nSUCCÈS : {exe_path}")
    else:
        print(f"\nLe build semble avoir échoué (pas de .exe trouvé dans {DIST})")
        sys.exit(1)


if __name__ == "__main__":
    main()
