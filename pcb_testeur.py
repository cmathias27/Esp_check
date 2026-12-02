#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PCB Testeur - Simulation complète de carte ESP32 (projet Juva4Dash)

Fonctionnement :
1. L'utilisateur sélectionne un projet EasyEDA (.epro / .erpo2 = ZIP)
2. L'utilisateur sélectionne un firmware Arduino (.ino)
3. L'appli lance 3 niveaux de simulation :
   - Niveau 1 : continuité électrique du PCB (courts-circuits, broches en l'air, alimentations)
   - Niveau 2 : correspondance GPIO firmware <-> nets PCB
   - Niveau 3 : verification des composants (donnees .epro + LCSC en ligne si disponible)
4. Affichage du resultat OK/KO par niveau + aperçu visuel du PCB

Zéro installation requise pour l'utilisateur final : .exe autonome via PyInstaller.
"""

import json
import zipfile
import re
import os
import sys
import threading
import urllib.request
import urllib.error
from html.parser import HTMLParser

import tkinter as tk
from tkinter import ttk, filedialog, messagebox


# ============================================================================
# UTILITAIRES
# ============================================================================

def _num(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _clean_name(name):
    """Nettoie un nom de net/pin pour comparaison : minuscules, supprime PIN_, espaces, tirets."""
    if not name:
        return ""
    n = str(name).strip().lower()
    if n.startswith("pin_"):
        n = n[4:]
    n = re.sub(r'[^a-z0-9]', '', n)
    return n


# ============================================================================
# PARSER PROJET EASYEDA (.epro / .erpo2 = ZIP)
# ============================================================================

def parse_epro(path):
    """
    Ouvre un fichier .epro (ZIP EasyEDA) et en extrait :
      - composants (designator, ref LCSC, manufacturer, ratings, footprint...)
      - nets (noms des reseaux electriques)
      - lignes/pistes (LINE, POLY) avec couche et coordonnees
      - pads (PAD) avec position et net
      - vias (VIA) avec position et net
      - composants places sur le PCB (COMPONENT)
    Retourne un dict.
    """
    result = {
        "components": [],      # depuis project.json (devices)
        "placed_components": [],  # depuis PCB (COMPONENT place)
        "nets": [],
        "lines": [],
        "polys": [],
        "pads": [],
        "vias": [],
        "title": "",
        "error": None,
        "lcsc_parts": {},      # designator -> {manufacturer_part, lcsc_name, voltage, current...}
    }

    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:
        result["error"] = f"Impossible d'ouvrir le fichier .epro : {exc}"
        return result

    # --- project.json : titre + devices (composants avec refs LCSC) --------
    try:
        pj = json.loads(zf.read("project.json").decode("utf-8", errors="replace"))
        result["title"] = pj.get("config", {}).get("title", "")

        devices = pj.get("devices", {}) or {}
        for uuid, dev in devices.items():
            attr = dev.get("attributes", {}) or {}
            comp = {
                "uuid": uuid,
                "designator": attr.get("Designator", ""),
                "footprint": attr.get("Footprint", ""),
                "lcsc_name": attr.get("LCSC Part Name", ""),
                "manufacturer": attr.get("Manufacturer", ""),
                "manufacturer_part": attr.get("Manufacturer Part", ""),
                "supplier_part": attr.get("Supplier Part", ""),
                "pins": attr.get("Number of Pins", ""),
                "pitch": attr.get("Pitch", ""),
                "current_rating": attr.get("Current Rating", ""),
                "voltage_rating": attr.get("Voltage Rating", ""),
                "operating_temp": attr.get("Operating Temperature", ""),
                "datasheet": attr.get("Datasheet", ""),
                "3d_model": attr.get("3D Model", ""),
            }
            result["components"].append(comp)
            if comp["designator"]:
                result["lcsc_parts"][comp["designator"]] = comp
    except Exception as exc:
        result["error"] = (result["error"] or "") + f"\nproject.json : {exc}"

    # --- Fichiers PCB (.epcb) : pistes, pads, nets, composants places ------
    pcb_files = [n for n in zf.namelist() if n.startswith("PCB/") and n.endswith(".epcb")]
    for pcb_name in pcb_files:
        try:
            raw = zf.read(pcb_name).decode("utf-8", errors="replace")
        except Exception:
            continue
        for line in raw.split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                arr = json.loads(line)
            except Exception:
                continue
            if not isinstance(arr, list) or len(arr) == 0:
                continue

            kind = arr[0]

            if kind == "NET":
                if len(arr) >= 2 and arr[1]:
                    result["nets"].append(arr[1])

            elif kind == "LINE":
                if len(arr) >= 8:
                    result["lines"].append({
                        "id": str(arr[1]) if len(arr) > 1 else "",
                        "net": str(arr[2]) if len(arr) > 2 else "",
                        "layer": _num(arr[3]) if len(arr) > 3 else 0,
                        "x1": _num(arr[4]) if len(arr) > 4 else 0,
                        "y1": _num(arr[5]) if len(arr) > 5 else 0,
                        "x2": _num(arr[6]) if len(arr) > 6 else 0,
                        "y2": _num(arr[7]) if len(arr) > 7 else 0,
                        "width": _num(arr[8]) if len(arr) > 8 else 0,
                    })

            elif kind == "POLY":
                if len(arr) >= 4:
                    result["polys"].append({
                        "id": str(arr[1]) if len(arr) > 1 else "",
                        "net": str(arr[2]) if len(arr) > 2 else "",
                        "layer": _num(arr[3]) if len(arr) > 3 else 0,
                    })

            elif kind == "PAD":
                if len(arr) >= 8:
                    result["pads"].append({
                        "id": str(arr[1]) if len(arr) > 1 else "",
                        "comp_ref": str(arr[2]) if len(arr) > 2 else "",
                        "net": str(arr[4]) if len(arr) > 4 else "",
                        "layer": _num(arr[5]) if len(arr) > 5 else 0,
                        "x": _num(arr[6]) if len(arr) > 6 else 0,
                        "y": _num(arr[7]) if len(arr) > 7 else 0,
                    })

            elif kind == "VIA":
                if len(arr) >= 7:
                    result["vias"].append({
                        "id": str(arr[1]) if len(arr) > 1 else "",
                        "net": str(arr[4]) if len(arr) > 4 else "",
                        "x": _num(arr[5]) if len(arr) > 5 else 0,
                        "y": _num(arr[6]) if len(arr) > 6 else 0,
                    })

            elif kind == "COMPONENT":
                if len(arr) >= 7:
                    attrs = arr[6] if isinstance(arr[6], dict) else {}
                    result["placed_components"].append({
                        "ref": str(arr[1]) if len(arr) > 1 else "",
                        "footprint": str(arr[2]) if len(arr) > 2 else "",
                        "x": _num(arr[3]) if len(arr) > 3 else 0,
                        "y": _num(arr[4]) if len(arr) > 4 else 0,
                        "rotation": _num(arr[5]) if len(arr) > 5 else 0,
                        "attrs": attrs,
                    })

    zf.close()
    return result


# ============================================================================
# PARSER FIRMWARE ARDUINO (.ino + includes recursifs)
# ============================================================================

def _read_includes(path, seen=None):
    """Lit un .ino et tous ses #include \"...\" locaux recursivement."""
    if seen is None:
        seen = set()
    abspath = os.path.abspath(path)
    if abspath in seen:
        return "", []
    seen.add(abspath)

    try:
        with open(abspath, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception:
        return "", [abspath]

    base_dir = os.path.dirname(abspath)
    files = [abspath]

    inc_re = re.compile(r'#include\s+"([^"]+)"')
    for m in inc_re.finditer(text):
        inc_path = os.path.join(base_dir, m.group(1))
        sub_text, sub_files = _read_includes(inc_path, seen)
        text += "\n" + sub_text
        files.extend(sub_files)

    return text, files


def parse_firmware(path):
    """
    Extrait d'un fichier .ino (et ses #include locaux) :
      - #define PIN_XXX NN -> liste de (nom, gpio)
      - usages de GPIO : digitalWrite, pinMode, analogRead, digitalRead
    """
    result = {
        "pins": [],
        "used_gpios": set(),
        "files_read": [],
        "error": None,
    }

    try:
        text, files_read = _read_includes(path)
        result["files_read"] = files_read
    except Exception as exc:
        result["error"] = f"Impossible de lire le firmware : {exc}"
        return result

    if not text:
        result["error"] = f"Firmware vide ou illisible : {path}"
        return result

    # #define PIN_NOM 21
    pin_re = re.compile(
        r'#define\s+(PIN_[A-Za-z0-9_]+)\s+(-?\d+)',
        re.IGNORECASE,
    )
    for m in pin_re.finditer(text):
        name = m.group(1)
        gpio = int(m.group(2))
        result["pins"].append((name, gpio))
        if gpio >= 0:
            result["used_gpios"].add(gpio)

    # digitalWrite(2, HIGH) / pinMode(2, OUTPUT) / analogRead(34) / digitalRead(X)
    usage_re = re.compile(
        r'(?:digitalWrite|pinMode|analogRead|digitalRead)\s*\(\s*(-?\d+)\s*,?',
    )
    for m in usage_re.finditer(text):
        gpio = int(m.group(1))
        if gpio >= 0:
            result["used_gpios"].add(gpio)

    return result


# ============================================================================
# CLIENT LCSC (optionnel, en ligne, sans cle API)
# ============================================================================

class LCSCSearchParser(HTMLParser):
    """Extrait tres sommairement les infos d'une page de recherche LCSC."""
    def __init__(self):
        super().__init__()
        self.data = {}
        self._capture = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        # Tres basique : on capture juste si on trouve des patterns connus
        pass

    def handle_data(self, data):
        pass


def lcsc_lookup(lcsc_part_name, timeout=8):
    """
    Tente de recuperer les caracteristiques d'un composant sur LCSC.
    Sans cle API : scraping tres basique. Retourne un dict ou None en cas d'echec.
    """
    if not lcsc_part_name:
        return None

    url = "https://www.lcsc.com/search?q=" + urllib.parse.quote(lcsc_part_name)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None

    # Extraction tres sommaire : on cherche des mots-cles dans le HTML
    info = {}
    m = re.search(r'Voltage[^\n]{0,80}', html, re.IGNORECASE)
    if m:
        info["voltage"] = m.group(0)[:80]
    m = re.search(r'Current[^\n]{0,80}', html, re.IGNORECASE)
    if m:
        info["current"] = m.group(0)[:80]
    m = re.search(r'Tolerance[^\n]{0,80}', html, re.IGNORECASE)
    if m:
        info["tolerance"] = m.group(0)[:80]
    return info if info else None


# ============================================================================
# NIVEAU 1 — CONTINUITE ELECTRIQUE
# ============================================================================

def simulate_level1(pcb):
    """
    Verifie la continuite électrique du PCB :
      - Pas de courts-circuits entre nets differents (segments qui se touchent)
      - Pas de broches en l'air (composant place sans piste sur un de ses pads)
      - Alimentations presentes (GND, 3V3, 12V, VCC)
    """
    issues = []
    ok_items = []

    nets = list(set(pcb.get("nets", [])))
    net_set = set(n.lower() for n in nets)

    # --- Verification alimentations presentes ---
    power_nets = {"gnd", "3v3", "vcc", "12v", "5v"}
    found_power = net_set & power_nets
    for p in sorted(power_nets & net_set):
        ok_items.append(f"Alimentation presente : {p}")
    for p in sorted(power_nets - net_set):
        issues.append(f"Alimentation manquante : {p} non trouvée dans les nets du PCB")

    # --- Verification courts-circuits (simplifie : segments de nets differents a memes coordonnees) ---
    # Grouper les segments par net
    segments_by_net = {}
    for l in pcb.get("lines", []):
        net = l.get("net", "")
        if net:
            segments_by_net.setdefault(net, []).append(l)
    for p in pcb.get("pads", []):
        net = p.get("net", "")
        if net:
            segments_by_net.setdefault(net, []).append(p)

    net_names = list(segments_by_net.keys())
    short_circuits = 0
    TOL = 0.5  # tolerance en mils pour considerer un contact
    for i in range(len(net_names)):
        for j in range(i + 1, len(net_names)):
            n1, n2 = net_names[i], net_names[j]
            if n1.lower() == n2.lower():
                continue
            for s1 in segments_by_net.get(n1, []):
                for s2 in segments_by_net.get(n2, []):
                    # Test simple : meme point (x,y) sur un pad/via ou extrémité de ligne
                    pts1 = [(s1.get("x", 0), s1.get("y", 0))]
                    if "x1" in s1:
                        pts1 += [(s1["x1"], s1["y1"]), (s1["x2"], s1["y2"])]
                    pts2 = [(s2.get("x", 0), s2.get("y", 0))]
                    if "x1" in s2:
                        pts2 += [(s2["x1"], s2["y1"]), (s2["x2"], s2["y2"])]
                    for p1 in pts1:
                        for p2 in pts2:
                            if abs(p1[0] - p2[0]) < TOL and abs(p1[1] - p2[1]) < TOL:
                                short_circuits += 1
                                issues.append(
                                    f"Court-circuit potentiel entre '{n1}' et '{n2}' "
                                    f"aux coordonnees ({p1[0]}, {p1[1]})"
                                )
                                break
                        if short_circuits > 20:  # limiter le bruit
                            break
                    if short_circuits > 20:
                        break
                if short_circuits > 20:
                    break
            if short_circuits > 20:
                break

    if short_circuits == 0:
        ok_items.append("Aucun court-circuit detecte entre les nets")

    # --- Broches en l'air : composant place mais aucun de ses pads sur un net avec piste ---
    pads_with_net = {p.get("id") for p in pcb.get("pads", []) if p.get("net")}
    nets_with_track = {l.get("net") for l in pcb.get("lines", []) if l.get("net")}
    nets_with_track |= {v.get("net") for v in pcb.get("vias", []) if v.get("net")}

    floating = 0
    for comp in pcb.get("placed_components", []):
        ref = comp.get("ref", "")
        comp_pads = [p for p in pcb.get("pads", []) if p.get("comp_ref") == ref]
        if not comp_pads:
            continue
        has_connection = any(
            p.get("net") and p.get("net") in nets_with_track
            for p in comp_pads
        )
        if not has_connection:
            floating += 1
            issues.append(f"Composant '{ref}' : aucun pad connecte a une piste (broche en l'air)")

    if floating == 0:
        ok_items.append("Tous les composantes places ont au moins une connexion piste")

    return {
        "ok": ok_items,
        "issues": issues,
        "score": max(0, 100 - len(issues) * 10),
    }


# ============================================================================
# NIVEAU 2 — LOGIQUE FIRMWARE <-> PCB
# ============================================================================

def simulate_level2(pcb, firmware):
    """
    Verifie que chaque GPIO declaree dans le firmware a un net correspondant sur le PCB.
    Correspondance souple : nom court de la pin contenu dans le nom du net (ou inverse).
    """
    pcb_net_names = [str(n) for n in pcb.get("nets", [])]
    pcb_net_clean = [_clean_name(n) for n in pcb_net_names]

    ok_pins = []
    missing = []

    for name, gpio in firmware.get("pins", []):
        short = _clean_name(name)
        found = False
        matched_net = None
        for net_orig, net_cl in zip(pcb_net_names, pcb_net_clean):
            if short and (short in net_cl or net_cl in short or str(gpio) in net_cl):
                found = True
                matched_net = net_orig
                break
        if found:
            ok_pins.append((name, gpio, matched_net))
        else:
            missing.append((name, gpio))

    # Nets PCB sans correspondance firmware (info)
    firmware_names_clean = [_clean_name(n) for n, _ in firmware.get("pins", [])]
    extra_nets = []
    for net_orig, net_cl in zip(pcb_net_names, pcb_net_clean):
        if net_cl and not any(net_cl in fn or fn in net_cl for fn in firmware_names_clean if fn):
            extra_nets.append(net_orig)

    return {
        "all_ok": len(missing) == 0,
        "total": len(firmware.get("pins", [])),
        "ok": ok_pins,
        "missing": missing,
        "extra_nets": extra_nets[:30],
        "score": max(0, int(100 * len(ok_pins) / max(1, len(firmware.get("pins", []))))),
    }


# ============================================================================
# NIVEAU 3 — COMPOSANTS
# ============================================================================

def simulate_level3(pcb, lcsc_client=None):
    """
    Verifie les composants places sur le PCB.
    Utilise les donnees du .epro (LCSC Part, ratings) et tente de completer via LCSC en ligne.
    """
    issues = []
    ok_items = []
    checked = 0

    # Index des composants du project.json par designator
    comp_db = {}
    for c in pcb.get("components", []):
        if c.get("designator"):
            comp_db[c["designator"]] = c

    # Pour chaque composant place sur le PCB
    for comp in pcb.get("placed_components", []):
        ref = comp.get("ref", "")
        if not ref:
            continue
        checked += 1

        db_comp = comp_db.get(ref, {})
        lcsc_name = db_comp.get("lcsc_name", "")
        manufacturer = db_comp.get("manufacturer", "")
        voltage_rating = db_comp.get("voltage_rating", "")
        current_rating = db_comp.get("current_rating", "")

        # Verification basique : le composant a une reference LCSC ?
        if lcsc_name or manufacturer:
            ok_items.append(f"{ref} : reference identifiee ({lcsc_name or manufacturer})")
        else:
            issues.append(f"{ref} : aucune reference LCSC/fabricant trouvee")
            continue

        # Verification tension si rating connu et composant sur un net d'alimentation
        # On recupere les nets des pads de ce composant
        comp_nets = set()
        for p in pcb.get("pads", []):
            if p.get("comp_ref") == ref and p.get("net"):
                comp_nets.add(p.get("net"))

        power_nets = {"12v", "5v", "3v3", "vcc", "gnd"}
        for net in comp_nets:
            net_l = _clean_name(net)
            if net_l in power_nets and net_l != "gnd":
                # Si le composant est sur 12V/5V/3.3V et qu'il a un voltage rating, verifier cohérence
                if voltage_rating:
                    try:
                        v_rating = float(re.search(r'[\d.]+', str(voltage_rating)).group(0))
                        v_net = 12 if "12v" in net_l else (5 if "5v" in net_l else 3.3)
                        if v_net > v_rating:
                            issues.append(
                                f"{ref} sur {net} : tension ({v_net}V) > rating ({v_rating}V)"
                            )
                        else:
                            ok_items.append(f"{ref} sur {net} : tension compatible ({v_rating}V >= {v_net}V)")
                    except Exception:
                        pass

        # Tentative LCSC en ligne (optionnel, non bloquant)
        if lcsc_client and lcsc_name:
            try:
                extra = lcsc_client(lcsc_name)
                if extra:
                    ok_items.append(f"{ref} : donnees LCSC recuperees ({lcsc_name})")
            except Exception:
                pass  # silencieux, pas bloquant

    if checked == 0:
        return {"ok": [], "issues": ["Aucun composant place trouve sur le PCB"], "score": 0}

    return {
        "ok": ok_items,
        "issues": issues,
        "checked": checked,
        "score": max(0, 100 - len(issues) * 5),
    }


# ============================================================================
# APPLICATION TKINTER
# ============================================================================

LAYER_COLORS = {
    1: "#ff0000",   # TOP
    2: "#0000ff",   # BOTTOM
    3: "#ffcc00",   # TOP_SILK
    4: "#66cc33",   # BOT_SILK
    11: "#ff00ff",  # OUTLINE
}


class PCBTesteurApp:
    def __init__(self, root):
        self.root = root
        self.root.title("PCB Testeur - Simulation carte ESP32")
        self.root.geometry("1000x750")

        self.epro_path = tk.StringVar()
        self.ino_path = tk.StringVar()
        self.pcb_data = None
        self.fw_data = None
        self.results = {}

        self._build_ui()

    def _build_ui(self):
        # --- Fichiers ---
        frame_files = ttk.LabelFrame(self.root, text="Fichiers", padding=10)
        frame_files.pack(fill="x", padx=10, pady=5)

        ttk.Label(frame_files, text="Projet EasyEDA (.epro / .erpo2):").grid(
            row=0, column=0, sticky="w")
        ttk.Entry(frame_files, textvariable=self.epro_path, width=70).grid(
            row=0, column=1, padx=5, pady=2, sticky="we")
        ttk.Button(frame_files, text="Parcourir",
                   command=self._choose_epro).grid(row=0, column=2, padx=5)

        ttk.Label(frame_files, text="Firmware Arduino (.ino):").grid(
            row=1, column=0, sticky="w")
        ttk.Entry(frame_files, textvariable=self.ino_path, width=70).grid(
            row=1, column=1, padx=5, pady=2, sticky="we")
        ttk.Button(frame_files, text="Parcourir",
                   command=self._choose_ino).grid(row=1, column=2, padx=5)

        frame_files.columnconfigure(1, weight=1)

        # --- Bouton tester ---
        frame_btn = ttk.Frame(self.root, padding=10)
        frame_btn.pack(fill="x")
        self.btn_test = ttk.Button(frame_btn, text="LANCER LA SIMULATION (3 NIVEAUX)",
                                   command=self._run_test)
        self.btn_test.pack()

        # --- Resultats texte ---
        frame_res = ttk.LabelFrame(self.root, text="Resultats de la simulation", padding=10)
        frame_res.pack(fill="both", expand=True, padx=10, pady=5)

        self.txt_result = tk.Text(frame_res, height=16, wrap="word",
                                  font=("Consolas", 10))
        self.txt_result.pack(fill="both", expand=True, side="left")
        scroll = ttk.Scrollbar(frame_res, orient="vertical",
                               command=self.txt_result.yview)
        scroll.pack(side="right", fill="y")
        self.txt_result.configure(yscrollcommand=scroll.set)

        # --- Aperçu PCB ---
        frame_viz = ttk.LabelFrame(self.root, text="Aperçu PCB (couches cuivre)", padding=5)
        frame_viz.pack(fill="both", expand=True, padx=10, pady=5)

        self.canvas = tk.Canvas(frame_viz, bg="#1e1e1e", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)

        # --- Statut ---
        self.status = tk.StringVar(value="Prêt. Sélectionnez les deux fichiers, puis lancez la simulation.")
        ttk.Label(self.root, textvariable=self.status, relief="sunken",
                  anchor="w").pack(fill="x", padx=10, pady=2)

    def _choose_epro(self):
        path = filedialog.askopenfilename(
            title="Sélectionner le projet EasyEDA",
            filetypes=[("Projet EasyEDA", "*.epro *.erpo2"), ("Tous les fichiers", "*.*")])
        if path:
            self.epro_path.set(path)

    def _choose_ino(self):
        path = filedialog.askopenfilename(
            title="Sélectionner le firmware Arduino",
            filetypes=[("Arduino sketch", "*.ino"), ("Tous les fichiers", "*.*")])
        if path:
            self.ino_path.set(path)

    def _run_test(self):
        epro = self.epro_path.get().strip()
        ino = self.ino_path.get().strip()

        if not epro:
            messagebox.showwarning("Fichier manquant",
                                   "Veuillez sélectionner un projet EasyEDA (.epro).")
            return
        if not ino:
            messagebox.showwarning("Fichier manquant",
                                   "Veuillez sélectionner un firmware (.ino).")
            return

        self.btn_test.state(["disabled"])
        self.status.set("Parsing des fichiers...")
        self.root.update_idletasks()

        # Lancer dans un thread pour ne pas bloquer l'interface
        threading.Thread(target=self._test_thread, args=(epro, ino), daemon=True).start()

    def _test_thread(self, epro, ino):
        try:
            self.pcb_data = parse_epro(epro)
            if self.pcb_data.get("error"):
                self.root.after(0, lambda: self._affiche_erreur(self.pcb_data["error"]))
                return

            self.fw_data = parse_firmware(ino)
            if self.fw_data.get("error"):
                self.root.after(0, lambda: self._affiche_erreur(self.fw_data["error"]))
                return

            # Niveau 1
            self.status.set("Niveau 1 : continuite électrique...")
            self.root.update_idletasks()
            r1 = simulate_level1(self.pcb_data)

            # Niveau 2
            self.status.set("Niveau 2 : logique firmware <-> PCB...")
            r2 = simulate_level2(self.pcb_data, self.fw_data)

            # Niveau 3
            self.status.set("Niveau 3 : composants (LCSC en ligne si disponible)...")
            lcsc_fn = lcsc_lookup  # fonction optionnelle
            r3 = simulate_level3(self.pcb_data, lcsc_client=lcsc_fn)

            self.results = {"level1": r1, "level2": r2, "level3": r3}

            self.root.after(0, self._afficher_resultats)
            self.root.after(0, self._dessiner_pcb)
            self.root.after(0, lambda: self.status.set("Simulation terminée."))

        except Exception as exc:
            self.root.after(0, lambda e=exc: self._affiche_erreur(str(e)))
        finally:
            self.root.after(0, lambda: self.btn_test.state(["!disabled"]))

    def _affiche_erreur(self, msg):
        self.txt_result.delete("1.0", tk.END)
        self.txt_result.insert(tk.END, f"ERREUR :\n{msg}\n")
        messagebox.showerror("Erreur", msg)

    def _afficher_resultats(self):
        r1 = self.results["level1"]
        r2 = self.results["level2"]
        r3 = self.results["level3"]

        lines = []
        lines.append("=" * 60)
        lines.append("PCB TESTEUR - RESULTATS DE SIMULATION")
        lines.append(f"Projet PCB : {self.pcb_data.get('title', '(sans nom)')}")
        lines.append(f"Firmware   : {os.path.basename(self.ino_path.get())}")
        lines.append("=" * 60)
        lines.append("")

        # Score global
        scores = [r1["score"], r2["score"], r3["score"]]
        global_score = int(sum(scores) / 3)
        lines.append(f"SCORE GLOBAL : {global_score}/100")
        lines.append(f"  Niveau 1 (Continuité)   : {r1['score']}/100")
        lines.append(f"  Niveau 2 (Firmware<->PCB): {r2['score']}/100")
        lines.append(f"  Niveau 3 (Composants)   : {r3['score']}/100")
        lines.append("")

        # --- Niveau 1 ---
        lines.append("-" * 60)
        lines.append("NIVEAU 1 — CONTINUITÉ ÉLECTRIQUE DU PCB")
        lines.append("-" * 60)
        for item in r1["ok"]:
            lines.append(f"  [OK] {item}")
        if r1["issues"]:
            lines.append("  PROBLÈMES :")
            for item in r1["issues"]:
                lines.append(f"  [KO] {item}")
        else:
            lines.append("  Aucun problème détecté.")
        lines.append("")

        # --- Niveau 2 ---
        lines.append("-" * 60)
        lines.append("NIVEAU 2 — LOGIQUE FIRMWARE <-> PCB")
        lines.append("-" * 60)
        lines.append(f"  Broches définies dans le firmware : {r2['total']}")
        lines.append(f"  Avec net correspondant sur PCB    : {len(r2['ok'])}")
        lines.append(f"  Sans net correspondant            : {len(r2['missing'])}")
        for name, gpio, net in r2["ok"]:
            lines.append(f"  [OK] {name} = GPIO {gpio} -> net '{net}'")
        if r2["missing"]:
            lines.append("  MANQUANTS :")
            for name, gpio in r2["missing"]:
                lines.append(f"  [KO] {name} = GPIO {gpio} -> aucun net sur le PCB")
        if r2.get("extra_nets"):
            lines.append("  Nets PCB sans broche firmware (info) :")
            for net in r2["extra_nets"]:
                lines.append(f"    - {net}")
        lines.append("")

        # --- Niveau 3 ---
        lines.append("-" * 60)
        lines.append("NIVEAU 3 — VÉRIFICATION DES COMPOSANTS")
        lines.append("-" * 60)
        lines.append(f"  Composants vérifiés : {r3.get('checked', 0)}")
        for item in r3["ok"][:30]:
            lines.append(f"  [OK] {item}")
        if len(r3["ok"]) > 30:
            lines.append(f"  ... et {len(r3['ok']) - 30} autres OK")
        if r3["issues"]:
            lines.append("  PROBLÈMES :")
            for item in r3["issues"]:
                lines.append(f"  [KO] {item}")
        else:
            lines.append("  Aucun problème détecté.")
        lines.append("")

        lines.append("=" * 60)
        lines.append("NOTE : c'est une simulation virtuelle de cohérence. Elle ne")
        lines.append("remplace pas une vérification électrique complète ni un")
        lines.append("prototype physique. Le niveau 3 LCSC en ligne est optionnel")
        lines.append("et peut être indisponible sans connexion Internet.")
        self.txt_result.delete("1.0", tk.END)
        self.txt_result.insert(tk.END, "\n".join(lines))

    def _dessiner_pcb(self):
        """Dessine un aperçu simple du PCB sur le canvas."""
        self.canvas.delete("all")
        if not self.pcb_data:
            return

        lines = self.pcb_data.get("lines", [])
        if not lines:
            self.canvas.create_text(100, 100, text="Aucune piste PCB à afficher.",
                                    fill="white", anchor="nw")
            return

        xs, ys = [], []
        for l in lines:
            xs += [l["x1"], l["x2"]]
            ys += [l["y1"], l["y2"]]
        if not xs:
            return

        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        pad = 40
        width = max_x - min_x or 1000
        height = max_y - min_y or 1000

        self.canvas.update_idletasks()
        canvas_w = self.canvas.winfo_width() or 800
        canvas_h = self.canvas.winfo_height() or 600
        scale = min((canvas_w - 2 * pad) / width, (canvas_h - 2 * pad) / height)

        def cx(x):
            return pad + (x - min_x) * scale + (canvas_w - width * scale) / 2

        def cy(y):
            return pad + (max_y - y) * scale + (canvas_h - height * scale) / 2

        # Pistes par couche
        for l in lines:
            color = LAYER_COLORS.get(l["layer"], "#888888")
            w = max(1, l["width"] * scale / 40.0)
            self.canvas.create_line(cx(l["x1"]), cy(l["y1"]),
                                    cx(l["x2"]), cy(l["y2"]),
                                    fill=color, width=w)

        # Pads
        for p in self.pcb_data.get("pads", [])[:800]:
            self.canvas.create_oval(cx(p["x"]) - 2, cy(p["y"]) - 2,
                                    cx(p["x"]) + 2, cy(p["y"]) + 2,
                                    fill="#ffffff", outline="")

        # Légende
        self.canvas.create_text(10, 10, text="TOP=rouge  BOTTOM=bleu  SILK=jaune/vert  OUTLINE=magenta",
                                fill="#aaaaaa", anchor="w", font=("Consolas", 9))


def main():
    root = tk.Tk()
    app = PCBTesteurApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
