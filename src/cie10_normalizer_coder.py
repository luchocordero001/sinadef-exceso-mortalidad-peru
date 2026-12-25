#!/usr/bin/env python3
"""
Motor de Normalizacion Clinica, Codificacion CIE-10 y Seleccion de Causa Basica (UCOD)
segun reglas OMS CIE-10 Volumen 2 para SINADEF (Peru).

Capas:
  1. Normalizador clinico peruano (Unicode, ortografia, abreviaturas locales).
  2. Diccionario empirico de consenso entrenado en SINADEF 2017-2025 (~3.2M pares)
     + validacion estricta fuera de tiempo (out-of-time) en SINADEF 2026.
  3. Reglas lexicas OMS CIE-10 en espanol para expresiones de alto volumen sin codigo.
  4. Extraccion del residuo textual no resuelto de dic 2026 para el Agente Especialista CIE-10
     (e ingesta automatica de data/ref/cie10_agent_dictionary.json si ya fue generado).
  5. Motor deterministico de Seleccion de Causa Basica de Defuncion (UCOD - CIE-10 Vol. 2):
     Principio General, Reglas 1-3 y Reglas de Modificacion A-F (resolviendo garbage codes).
"""

import glob
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import duckdb

BASE_DIR = Path(r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia")
DATA_RAW = BASE_DIR / "data" / "raw"
DATA_REF = BASE_DIR / "data" / "ref"
WEB_DATA = BASE_DIR / "web" / "data"

DATA_REF.mkdir(parents=True, exist_ok=True)
WEB_DATA.mkdir(parents=True, exist_ok=True)

CIE_VALID_RE = re.compile(r"^[A-Z][0-9]{2}[0-9A-Z]?$")

# ---------------------------------------------------------------------------
# 1. NORMALIZADOR CLINICO PERUANO
# ---------------------------------------------------------------------------
ABBREV_PATTERNS = [
    (re.compile(r"\bIMA\b|\bIAM\b|\bI\.A\.M\.?\b"), "INFARTO AGUDO DE MIOCARDIO"),
    (re.compile(r"\bPCR\b|\bP\.C\.R\.?\b"), "PARO CARDIORESPIRATORIO"),
    (re.compile(r"\bFMO\b|\bF\.M\.O\.?\b|\bFOM\b|\bDOM\b"), "FALLA MULTIORGANICA"),
    (re.compile(r"\bIRA\b(?:\s+TIPO\s+[12I]+)?"), "INSUFICIENCIA RESPIRATORIA AGUDA"),
    (re.compile(r"\bDM\s*2\b|\bDM2\b|\bDM\s+II\b|\bDM\s+TIPO\s+2\b|\bDM\s+TIPO\s+II\b"), "DIABETES MELLITUS TIPO 2"),
    (re.compile(r"\bDM\s*1\b|\bDM1\b|\bDM\s+I\b|\bDM\s+TIPO\s+1\b"), "DIABETES MELLITUS TIPO 1"),
    (re.compile(r"\bHTA\b|\bH\.T\.A\.?\b"), "HIPERTENSION ARTERIAL"),
    (re.compile(r"\bACV\b|\bECV\b|\bDCV\b|\bEVC\b"), "ACCIDENTE CEREBROVASCULAR"),
    (re.compile(r"\bERC\b|\bIRC\b"), "ENFERMEDAD RENAL CRONICA"),
    (re.compile(r"\bLRA\b|\bIRA\s+RENAL\b"), "INSUFICIENCIA RENAL AGUDA"),
    (re.compile(r"\bICC\b"), "INSUFICIENCIA CARDIACA CONGESTIVA"),
    (re.compile(r"\bNAC\b"), "NEUMONIA ADQUIRIDA EN LA COMUNIDAD"),
    (re.compile(r"\bNIH\b|\bNAV\b"), "NEUMONIA INTRAHOSPITALARIA"),
    (re.compile(r"\bITU\b|\bIVU\b"), "INFECCION DEL TRACTO URINARIO"),
    (re.compile(r"\bSDRA\b|\bARDS\b"), "SINDROME DE DISTRES RESPIRATORIO AGUDO"),
    (re.compile(r"\bEPOC\b"), "ENFERMEDAD PULMONAR OBSTRUCTIVA CRONICA"),
    (re.compile(r"\bTBC\b|\bTB\s+PULMONAR\b"), "TUBERCULOSIS PULMONAR"),
    (re.compile(r"\bTEC\b"), "TRAUMATISMO ENCEFALOCRANEANO"),
    (re.compile(r"\bTVP\b"), "TROMBOSIS VENOSA PROFUNDA"),
    (re.compile(r"\bTEP\b"), "TROMBOEMBOLISMO PULMONAR"),
    (re.compile(r"\bHDA\b"), "HEMORRAGIA DIGESTIVA ALTA"),
    (re.compile(r"\bHDB\b"), "HEMORRAGIA DIGESTIVA BAJA"),
    (re.compile(r"\bFA\b"), "FIBRILACION AURICULAR"),
    (re.compile(r"\bVIH\b|\bHIV\b"), "INFECCION POR VIH"),
    (re.compile(r"\bNM\b"), "NEOPLASIA MALIGNA"),
    (re.compile(r"\bCA\s+DE\b"), "CANCER DE"),
    (re.compile(r"\bDENGUE\s+C/?S\s+ALARMA\b|\bDENGUE\s+CON\s+SIGNOS\s+DE\s+ALARMA\b"), "DENGUE CON SIGNOS DE ALARMA"),
    (re.compile(r"\bDENGUE\s+S/?S\s+ALARMA\b|\bDENGUE\s+SIN\s+SIGNOS\s+DE\s+ALARMA\b"), "DENGUE SIN SIGNOS DE ALARMA"),
]

PHRASE_CANONICAL = [
    (re.compile(r"\bPARO\s+CARDIO\s*[-]?\s*RESPIRATORIO\b|\bPARO\s+CARDIORRESPIRATORIO\b"), "PARO CARDIORESPIRATORIO"),
    (re.compile(r"\bFALLA\s+ORGANICA\s+MULTIPLE\b|\bFALLA\s+MULTI\s*[-]?\s*ORGANICA\b|\bDISFUNCION\s+ORGANICA\s+MULTIPLE\b|\bFALLO\s+MULTIORGANICO\b"), "FALLA MULTIORGANICA"),
    (re.compile(r"\bINFARTO\s+AGUDO\s+(?:AL|DEL|DE\s+EL)\s+MIOCARDIO\b"), "INFARTO AGUDO DE MIOCARDIO"),
    (re.compile(r"\bCHOQUE\s+SEPTICO\b"), "SHOCK SEPTICO"),
    (re.compile(r"\bCHOQUE\s+CARDIOGENICO\b"), "SHOCK CARDIOGENICO"),
    (re.compile(r"\bCHOQUE\s+HIPOVOLEMICO\b"), "SHOCK HIPOVOLEMICO"),
    (re.compile(r"\bCHOQUE\s+DISTRIBUTIVO\b"), "SHOCK DISTRIBUTIVO"),
    (re.compile(r"\bDIABETES\s+MELLITUS\s+TIPO\s+II\b"), "DIABETES MELLITUS TIPO 2"),
    (re.compile(r"\bDIABETES\s+MELLITUS\s+TIPO\s+I\b"), "DIABETES MELLITUS TIPO 1"),
    (re.compile(r"\bINSUFICIENCIA\s+RESPIRATORIA\s+AGUDA\s+TIPO\s+[12I]+\b"), "INSUFICIENCIA RESPIRATORIA AGUDA"),
    (re.compile(r"\bNEUMONIA\s+NO\s+ESPECIFICADA\b"), "NEUMONIA"),
    (re.compile(r"\bHIPERTENSION\s+ARTERIAL\s+ESENCIAL\b"), "HIPERTENSION ARTERIAL"),
    (re.compile(r"\bSEPSIS\s+DE\s+FOCO\s+RESPIRATORIO\b|\bSEPSIS\s+FOCO\s+RESPIRATORIO\b|\bSEPSIS\s+PULMONAR\b"), "SEPSIS DE FOCO RESPIRATORIO"),
    (re.compile(r"\bSEPSIS\s+DE\s+FOCO\s+URINARIO\b|\bSEPSIS\s+FOCO\s+URINARIO\b|\bUROSEPSIS\b"), "SEPSIS DE FOCO URINARIO"),
    (re.compile(r"\bSEPSIS\s+DE\s+FOCO\s+ABDOMINAL\b|\bSEPSIS\s+FOCO\s+ABDOMINAL\b"), "SEPSIS DE FOCO ABDOMINAL"),
]


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_cause_text(raw: str) -> str:
    if not raw:
        return ""
    s = strip_accents(str(raw).upper().strip())
    if s in ("", "SIN REGISTRO", "NULL", "NONE", "N/A", "-", ".", "NA", "NO APLICA", "NINGUNO", "NINGUNA"):
        return ""
    # Remove trailing CIE codes embedded in text like "(J96.0)" or "- I219"
    s = re.sub(r"\([A-Z][0-9]{2}\.?[0-9A-Z]?\)", " ", s)
    s = re.sub(r"[^A-Z0-9\s/\-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for pat, repl in ABBREV_PATTERNS:
        s = pat.sub(repl, s)
    for pat, repl in PHRASE_CANONICAL:
        s = pat.sub(repl, s)
    s = re.sub(r"\s+", " ", s).strip(" -/")
    return s


def clean_cie(raw: str) -> str:
    if not raw:
        return ""
    c = str(raw).upper().strip().replace(".", "").replace(" ", "")
    if c in ("", "SINREGISTRO", "NULL", "NONE"):
        return ""
    if CIE_VALID_RE.match(c):
        return c
    return ""


# ---------------------------------------------------------------------------
# 2. REGLAS LEXICAS OMS CIE-10 (para expresiones sin consenso empirico)
# ---------------------------------------------------------------------------
CURATED_WHO_RULES = [
    (re.compile(r"^DENGUE\s+GRAVE|^DENGUE\s+HEMORRAGICO|^CHOQUE\s+POR\s+DENGUE|^SHOCK\s+POR\s+DENGUE"), "A972", "WHO_RULE"),
    (re.compile(r"^DENGUE\s+CON\s+SIGNOS\s+DE\s+ALARMA"), "A971", "WHO_RULE"),
    (re.compile(r"^DENGUE\s+SIN\s+SIGNOS\s+DE\s+ALARMA"), "A970", "WHO_RULE"),
    (re.compile(r"\bDENGUE\b"), "A979", "WHO_RULE"),
    (re.compile(r"^FALLA\s+MULTIORGANICA|^FALLO\s+MULTIORGANICO|^SINDROME\s+DE\s+DISFUNCION\s+MULTIORGANICA"), "R688", "WHO_RULE"),
    (re.compile(r"^PROGRESION\s+DE\s+ENFERMEDAD|^ENFERMEDAD\s+TERMINAL|^CAUSA\s+DESCONOCIDA|^MUERTE\s+SUBITA"), "R99X", "WHO_RULE"),
    (re.compile(r"^PARO\s+CARDIORESPIRATORIO|^PARO\s+CARDIACO|^ASISTOLIA"), "I469", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+RESPIRATORIA\s+AGUDA"), "J960", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+RESPIRATORIA\s+CRONICA"), "J961", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+RESPIRATORIA"), "J969", "WHO_RULE"),
    (re.compile(r"^SHOCK\s+CARDIOGENICO"), "R570", "WHO_RULE"),
    (re.compile(r"^SHOCK\s+HIPOVOLEMICO"), "R571", "WHO_RULE"),
    (re.compile(r"^SHOCK\s+SEPTICO"), "R572", "WHO_RULE"),
    (re.compile(r"^SHOCK\s+DISTRIBUTIVO|^SHOCK\s+MIXTO|^SHOCK\s+REFRACTARIO|^SHOCK$"), "R578", "WHO_RULE"),
    (re.compile(r"^INFARTO\s+AGUDO\s+DE\s+MIOCARDIO"), "I219", "WHO_RULE"),
    (re.compile(r"^NEUMONIA\s+BACTERIANA|^NEUMONIA\s+INTRAHOSPITALARIA|^NEUMONIA\s+ASPIRATIVA"), "J159", "WHO_RULE"),
    (re.compile(r"^NEUMONIA\s+VIRAL"), "J129", "WHO_RULE"),
    (re.compile(r"^BRONCONEUMONIA"), "J180", "WHO_RULE"),
    (re.compile(r"^NEUMONIA\b"), "J189", "WHO_RULE"),
    (re.compile(r"^SEPSIS\s+DE\s+FOCO\s+RESPIRATORIO"), "J189", "WHO_RULE"),
    (re.compile(r"^SEPSIS\s+DE\s+FOCO\s+URINARIO"), "N390", "WHO_RULE"),
    (re.compile(r"^SEPSIS\s+DE\s+FOCO\s+ABDOMINAL"), "K659", "WHO_RULE"),
    (re.compile(r"^SEPSIS\b|^SEPTICEMIA\b"), "A419", "WHO_RULE"),
    (re.compile(r"^EDEMA\s+CEREBRAL"), "G936", "WHO_RULE"),
    (re.compile(r"^ENCEFALOPATIA\s+HIPOXICA|^ANOXIA\s+CEREBRAL"), "G931", "WHO_RULE"),
    (re.compile(r"^EDEMA\s+AGUDO\s+DE\s+PULMON"), "J81X", "WHO_RULE"),
    (re.compile(r"^FIBROSIS\s+PULMONAR"), "J841", "WHO_RULE"),
    (re.compile(r"^HIPERTENSION\s+ARTERIAL"), "I10X", "WHO_RULE"),
    (re.compile(r"^DIABETES\s+MELLITUS\s+TIPO\s+2"), "E119", "WHO_RULE"),
    (re.compile(r"^DIABETES\s+MELLITUS\s+TIPO\s+1"), "E109", "WHO_RULE"),
    (re.compile(r"^DIABETES\s+MELLITUS"), "E149", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+CARDIACA\s+CONGESTIVA|^INSUFICIENCIA\s+CARDIACA\s+DESCOMPENSADA"), "I500", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+CARDIACA"), "I509", "WHO_RULE"),
    (re.compile(r"^ENFERMEDAD\s+RENAL\s+CRONICA|^INSUFICIENCIA\s+RENAL\s+CRONICA"), "N189", "WHO_RULE"),
    (re.compile(r"^INSUFICIENCIA\s+RENAL\s+AGUDA|^LESION\s+RENAL\s+AGUDA"), "N179", "WHO_RULE"),
    (re.compile(r"^ACCIDENTE\s+CEREBROVASCULAR\s+HEMORRAGICO|^HEMORRAGIA\s+CEREBRAL|^HEMORRAGIA\s+INTRACEREBRAL"), "I619", "WHO_RULE"),
    (re.compile(r"^ACCIDENTE\s+CEREBROVASCULAR\s+ISQUEMICO|^INFARTO\s+CEREBRAL"), "I639", "WHO_RULE"),
    (re.compile(r"^ACCIDENTE\s+CEREBROVASCULAR"), "I64X", "WHO_RULE"),
    (re.compile(r"^CIRROSIS\s+HEPATICA"), "K746", "WHO_RULE"),
    (re.compile(r"^HEMORRAGIA\s+DIGESTIVA\s+ALTA"), "K922", "WHO_RULE"),
    (re.compile(r"^INFECCION\s+DEL\s+TRACTO\s+URINARIO"), "N390", "WHO_RULE"),
    (re.compile(r"^TROMBOEMBOLISMO\s+PULMONAR"), "I269", "WHO_RULE"),
    (re.compile(r"^SINDROME\s+DE\s+DISTRES\s+RESPIRATORIO"), "J80X", "WHO_RULE"),
    (re.compile(r"^ENFERMEDAD\s+PULMONAR\s+OBSTRUCTIVA\s+CRONICA"), "J449", "WHO_RULE"),
    (re.compile(r"^COVID\s*[-]?\s*19|^SARS\s*[-]?\s*COV"), "U071", "WHO_RULE"),
    (re.compile(r"^INFLUENZA"), "J111", "WHO_RULE"),
    (re.compile(r"^TUBERCULOSIS\s+PULMONAR"), "A150", "WHO_RULE"),
    (re.compile(r"^TRAUMATISMO\s+ENCEFALOCRANEANO"), "S069", "WHO_RULE"),
    (re.compile(r"^SENILIDAD"), "R54X", "WHO_RULE"),
]


# ---------------------------------------------------------------------------
# 3. MOTOR DE SELECCION DE CAUSA BASICA (UCOD) - REGLAS OMS CIE-10 VOLUMEN 2
# ---------------------------------------------------------------------------
# Tier-1/2 Garbage codes (GBD / WHO): terminal mechanisms or ill-defined signs
GARBAGE_3CHAR = {
    "I46",  # Paro cardiaco
    "J96",  # Insuficiencia respiratoria
    "R57",  # Choque / Shock (hipovolemico, cardiogenico, septico, etc.)
    "R99",  # Otras causas mal definidas y las no especificadas
    "R98",  # Muerte sin asistencia
    "R96",  # Muerte subita de causa desconocida
    "R09",  # Otros sintomas y signos respiratorios/circulatorios
    "R68",  # Otros sintomas generales (incl. Falla multiorganica)
    "R54",  # Senilidad (Regla A)
    "R53",  # Malestar y fatiga
    "R64",  # Caquexia
    "R00", "R06", "R50", "R55", "R56", "R58", "R60", "R65",
    "J81",  # Edema pulmonar (mecanismo terminal)
    "G93",  # Edema cerebral / encefalopatia anoxica (mecanismo terminal)
    "E86",  # Deplecion de volumen / deshidratacion (salvo si unica)
    "E87",  # Trastornos hidroelectroliticos / acidosis
    "I49",  # Otras arritmias cardiacas (mecanismo terminal)
    "I50",  # Insuficiencia cardiaca (garbage si hay causa subyacente especifica)
    "I51",  # Complicaciones mal definidas de enfermedad cardiaca
    "I10",  # Hipertension esencial (se liga con I50/N18/I60-I69 en Regla C)
    "A41",  # Septicemia no especificada (se reemplaza si hay foco: neumonia, dengue, ITU, abdomen)
    "A40",  # Septicemia estreptococica (si hay foco)
    "N17",  # Insuficiencia renal aguda (a menudo secundaria a shock/sepsis/dengue)
    "K92",  # Hemorragia gastrointestinal no especificada
}

# Codes that are STRICTLY terminal mechanisms (never valid UCOD if ANY other specific code exists)
STRICT_TERMINAL_3CHAR = {
    "I46", "J96", "R57", "R99", "R98", "R96", "R09", "R68", "R54", "R65", "J81", "G93", "E87", "I49"
}

# Specific infectious/acute causes that take priority over Sepsis (A41/A40/R572) & Terminal mechanisms
INFECTIOUS_FOCUS_3CHAR = {
    "A97", "A90", "A91",  # Dengue
    "J09", "J10", "J11", "J12", "J13", "J14", "J15", "J16", "J17", "J18", "J20", "J21", "J22", "J80", "U07",  # IRA/Neumonia/COVID
    "N39", "N10",  # ITU / Pielonefritis
    "K65", "K35", "K81", "K85",  # Peritonitis / Apendicitis / Colecistitis / Pancreatitis
    "A15", "A16", "A17", "A18", "A19",  # Tuberculosis
    "B20", "B21", "B22", "B23", "B24",  # VIH
    "L03", "L08", "M72",  # Celulitis / Fascitis necrotizante
    "G00", "G03", "G04",  # Meningitis / Encefalitis
}


def c3(code: str) -> str:
    return code[:3] if code and len(code) >= 3 else ""


def is_external(code: str) -> bool:
    return bool(code) and code[0] in ("V", "W", "X", "Y")


def is_injury(code: str) -> bool:
    return bool(code) and code[0] in ("S", "T")


def select_ucod_who_vol2(codes_part1: list[str], codes_part2: list[str], muerte_violenta: str = "") -> tuple[str, str]:
    """
    Implementacion estructurada de las Reglas de Mortalidad OMS CIE-10 Volumen 2:
      - Parte I: [A, B, C, D] (orden A=directa -> D=mas antigua/subyacente)
      - Parte II: [E, F] (condiciones contribuyentes)
    Retorna: (ucod_code, regla_aplicada)
    """
    p1 = [c for c in codes_part1 if c]
    p2 = [c for c in codes_part2 if c]
    all_codes = p1 + p2
    if not all_codes:
        return ("", "SIN_CAUSA")

    all_c3 = {c3(c) for c in all_codes}

    # Regla especial externa/violenta: si existe codigo V-Y en A-F, prima sobre trauma S-T
    ext_codes = [c for c in all_codes if is_external(c)]
    if ext_codes:
        return (ext_codes[-1], "REGLA_EXTERNA_VY")

    # Regla de especificidad / prioridad clinica Dengue (A97/A90/A91) frente a mecanismos terminales
    # (En OMS Vol. 2, A97 es causa infecciosa primaria altamente especifica; nunca es consecuencia de I46/J96/R57/A41)
    dengue_codes = [c for c in all_codes if c3(c) in ("A97", "A90", "A91")]
    if dengue_codes:
        # Regla D (Especificidad): A972 (grave) > A971 (alarma) > A970 > A979
        prio = {"A972": 4, "A91": 4, "A971": 3, "A970": 2, "A90": 2, "A979": 1, "A97": 1}
        best_d = max(dengue_codes, key=lambda x: prio.get(x, prio.get(c3(x), 0)))
        return (best_d, "REGLA_D_ESPECIFICIDAD_DENGUE")

    # Principio General: caminar Parte I desde la ultima linea informada (D -> C -> B -> A)
    # seleccionando la causa mas profunda que NO sea un mecanismo estrictamente terminal (Reglas A y B)
    candidate = ""
    rule = "PRINCIPIO_GENERAL"

    # Paso 1: buscar de D hacia A una causa NO estrictamente terminal y NO sepsis generica si hay foco
    p1_rev = list(reversed(p1))
    non_strict = [c for c in p1_rev if c3(c) not in STRICT_TERMINAL_3CHAR]

    if non_strict:
        # Preferir una causa verdaderamente especifica (no en GARBAGE_3CHAR)
        specific_p1 = [c for c in non_strict if c3(c) not in GARBAGE_3CHAR]
        if specific_p1:
            candidate = specific_p1[0]
            rule = "PRINCIPIO_GENERAL" if candidate == p1[-1] else "REGLA_B_TERMINAL_DESCARTADO"
        else:
            # En Parte I solo hay sepsis/HTA/IC/IRA/etc. Revisar si hay foco infeccioso o especifica en Parte II (Regla 3 / Mod. B)
            specific_p2 = [c for c in p2 if c3(c) not in GARBAGE_3CHAR]
            if specific_p2:
                candidate = specific_p2[0]
                rule = "REGLA_3_PARTE_II_ESPECIFICA"
            else:
                candidate = non_strict[0]
                rule = "REGLA_1_SECUENCIA_PARTE_I"
    else:
        # Toda Parte I son mecanismos terminales (ej. J960 / I469 / FMO). Buscar en Parte II (Regla B / Mal definida)
        non_strict_p2 = [c for c in p2 if c3(c) not in STRICT_TERMINAL_3CHAR]
        if non_strict_p2:
            specific_p2 = [c for c in non_strict_p2 if c3(c) not in GARBAGE_3CHAR]
            candidate = specific_p2[0] if specific_p2 else non_strict_p2[0]
            rule = "REGLA_B_RESCATE_PARTE_II"
        else:
            # Todo el certificado es terminal/mal definido
            candidate = p1[-1] if p1 else p2[0]
            rule = "SOLO_GARBAGE_TERMINAL"

    # Regla 3 + Modificacion C (Ligaduras OMS Vol. 2 frecuentes en Peru):
    cand3 = c3(candidate)

    # C1: Si el candidato es Sepsis (A41/A40) pero en el mismo certificado hay foco infeccioso (Neumonia, ITU, Peritonitis, TB)
    if cand3 in ("A41", "A40", "R57"):
        foci = [c for c in all_codes if c3(c) in INFECTIOUS_FOCUS_3CHAR]
        if foci:
            candidate = foci[-1]
            cand3 = c3(candidate)
            rule = "REGLA_3_FOCO_SEPSIS"

    # C2: Ligadura Hipertension (I10) con Insuficiencia Cardiaca (I50) -> I110; con ERC (N18) -> I120; con ambos -> I132
    if cand3 == "I10":
        has_ic = "I50" in all_c3
        has_erc = "N18" in all_c3
        if has_ic and has_erc:
            return ("I132", "REGLA_C_LIGADURA_HTA_IC_ERC")
        if has_ic:
            return ("I110", "REGLA_C_LIGADURA_HTA_IC")
        if has_erc:
            return ("I120", "REGLA_C_LIGADURA_HTA_ERC")
        # HTA con IAM (I21) o ACV (I60-I64): OMS Vol. 2 liga I10 -> IAM/ACV
        cv_acute = [c for c in all_codes if c3(c) in ("I21", "I22", "I60", "I61", "I62", "I63", "I64")]
        if cv_acute:
            return (cv_acute[0], "REGLA_C_LIGADURA_HTA_CV")

    # C3: Regla D (Especificidad en Neumonia): si candidato es J189 pero hay J15/J12/J10/U07 en el certificado
    if cand3 == "J18":
        spec_pneu = [c for c in all_codes if c3(c) in ("J09", "J10", "J11", "J12", "J13", "J14", "J15", "J16", "U07")]
        if spec_pneu:
            return (spec_pneu[0], "REGLA_D_ESPECIFICIDAD_NEUMONIA")

    # C4: Si el candidato es I50 (Insuf. cardiaca) pero existe IAM (I21), cardiopatia isquemica (I25) o diabetes (E10-E14)
    if cand3 == "I50":
        ic_und = [c for c in all_codes if c3(c) in ("I21", "I25", "I11", "I13", "I42", "E10", "E11", "E14")]
        if ic_und:
            return (ic_und[0], "REGLA_C_LIGADURA_IC_SUBYACENTE")

    # C5: Regla A (Senilidad R54): nunca seleccionar si existe otra condicion
    if cand3 == "R54":
        others = [c for c in all_codes if c3(c) != "R54"]
        if others:
            return (others[-1], "REGLA_A_SENILIDAD")

    return (candidate, rule)


def classify_bucket_cie(code: str, muerte_violenta: str = "") -> str:
    mv = (muerte_violenta or "").upper().strip()
    if mv not in ("", "SIN REGISTRO", "NO SE CONOCE") or is_external(code) or is_injury(code):
        return "Causas externas / violentas"
    c = c3(code)
    if not c:
        return "Sin causa / vacio"
    if c in ("A97", "A90", "A91"):
        return "Dengue (A97/A90/A91)"
    if c in ("J09", "J10", "J11", "J12", "J13", "J14", "J15", "J16", "J17", "J18", "J20", "J21", "J22", "J80", "U07"):
        return "Neumonia / IRA / Virus resp."
    if c in ("A40", "A41", "R65") or code == "R572":
        return "Sepsis / Shock septico (sin foco)"
    if c.startswith("I") and c not in ("I46", "I49"):
        return "Cardiovascular / Cerebrovascular"
    if c.startswith("C") or (c.startswith("D") and c <= "D48"):
        return "Neoplasias / Cancer"
    if c in ("E10", "E11", "E12", "E13", "E14", "N17", "N18", "N19", "E86", "T67"):
        return "Diabetes / Renal / Metabolico"
    if c in ("J44", "J45", "J84", "J47"):
        return "Respiratorio cronico (EPOC/Fibrosis)"
    if c.startswith("K"):
        return "Digestivo / Hepatico"
    if c in STRICT_TERMINAL_3CHAR or c.startswith("R"):
        return "Codigo basura / Terminal inespecifico"
    return "Otras causas especificas"


def main():
    csv_files = sorted(DATA_RAW.glob("sinadef_reunis_*.csv"))
    if not csv_files:
        raise FileNotFoundError("No sinadef_reunis_*.csv found")
    csv_path = str(csv_files[-1])
    print(f"[CIE-10 Engine] Loading: {csv_path}")

    con = duckdb.connect()
    con.execute(
        f"CREATE VIEW s AS SELECT * FROM read_csv('{csv_path}', delim=',', header=true, all_varchar=true, ignore_errors=true, strict_mode=false)"
    )

    # -----------------------------------------------------------------------
    # PASO A: Construir diccionario empirico de consenso en TRAIN (2017-2025)
    # y evaluar estrictamente OUT-OF-TIME en TEST (2026)
    # -----------------------------------------------------------------------
    print("[1/4] Extracting coded pairs 2017-2025 (train) & 2026 (out-of-time test)...")
    pair_sql = """
    WITH unpiv AS (
      SELECT CAST(ANIO AS INT) AS yr, DEBIDO_CAUSA_A AS txt, CAUSA_A_CIEX AS cie FROM s
      UNION ALL SELECT CAST(ANIO AS INT), DEBIDO_CAUSA_B, CAUSA_B_CIEX FROM s
      UNION ALL SELECT CAST(ANIO AS INT), DEBIDO_CAUSA_C, CAUSA_C_CIEX FROM s
      UNION ALL SELECT CAST(ANIO AS INT), DEBIDO_CAUSA_D, CAUSA_D_CIEX FROM s
      UNION ALL SELECT CAST(ANIO AS INT), DEBIDO_CAUSA_E, CAUSA_E_CIEX FROM s
      UNION ALL SELECT CAST(ANIO AS INT), DEBIDO_CAUSA_F, CAUSA_F_CIEX FROM s
    )
    SELECT
      CASE WHEN yr <= 2025 THEN 'TRAIN' ELSE 'TEST2026' END AS split,
      UPPER(TRIM(txt)) AS raw_txt,
      UPPER(TRIM(cie)) AS raw_cie,
      COUNT(*) AS cnt
    FROM unpiv
    WHERE txt IS NOT NULL AND UPPER(TRIM(txt)) NOT IN ('','SIN REGISTRO')
      AND cie IS NOT NULL AND regexp_matches(UPPER(TRIM(cie)), '^[A-Z][0-9]{2}[0-9A-Z]?$')
    GROUP BY 1, 2, 3
    """
    pair_rows = con.execute(pair_sql).fetchall()

    train_counts: dict[str, Counter] = defaultdict(Counter)
    test_pairs: list[tuple[str, str, int]] = []

    for split, rtxt, rcie, cnt in pair_rows:
        ntxt = normalize_cause_text(rtxt)
        ccie = clean_cie(rcie)
        if not ntxt or not ccie:
            continue
        if split == "TRAIN":
            train_counts[ntxt][ccie] += cnt
        else:
            test_pairs.append((ntxt, ccie, cnt))

    # Build consensus dictionary (min count >= 2, consensus >= 0.65)
    emp_dict: dict[str, dict] = {}
    for ntxt, ctr in train_counts.items():
        tot = sum(ctr.values())
        top_code, top_n = ctr.most_common(1)[0]
        conf = top_n / tot
        if tot >= 2 and conf >= 0.65:
            emp_dict[ntxt] = {"code": top_code, "conf": round(conf, 4), "support": tot}

    print(f"    Empirical consensus dictionary size: {len(emp_dict):,} normalized expressions")

    # Load Specialist Agent dictionary if present
    agent_dict_path = DATA_REF / "cie10_agent_dictionary.json"
    agent_dict = {}
    if agent_dict_path.exists():
        with open(agent_dict_path, "r", encoding="utf-8") as f:
            agent_dict = json.load(f)
        print(f"    Loaded Specialist CIE-10 Agent dictionary: {len(agent_dict):,} expressions")

    def predict_cie(norm_txt: str) -> tuple[str, str, float]:
        if not norm_txt:
            return ("", "EMPTY", 0.0)
        if norm_txt in emp_dict:
            e = emp_dict[norm_txt]
            return (e["code"], "EMPIRICAL_CONSENSUS", e["conf"])
        if norm_txt in agent_dict:
            a = agent_dict[norm_txt]
            return (a["code"], "AGENT_CIE10_OMS", float(a.get("conf", 0.90)))
        for pat, code, src in CURATED_WHO_RULES:
            if pat.search(norm_txt):
                return (code, src, 0.88)
        return ("", "UNRESOLVED", 0.0)

    # Evaluate on out-of-time 2026 coded pairs!
    print("[2/4] Running strict out-of-time benchmark on 2026 coded pairs...")
    tot_test = 0
    covered = 0
    exact_4 = 0
    exact_3 = 0
    exact_chap = 0
    by_chap_tp = Counter()
    by_chap_fp = Counter()
    by_chap_fn = Counter()

    for ntxt, true_cie, cnt in test_pairs:
        tot_test += cnt
        pred_cie, src, conf = predict_cie(ntxt)
        if pred_cie:
            covered += cnt
            if pred_cie == true_cie:
                exact_4 += cnt
            if c3(pred_cie) == c3(true_cie):
                exact_3 += cnt
            t_ch, p_ch = true_cie[0], pred_cie[0]
            if t_ch == p_ch:
                exact_chap += cnt
                by_chap_tp[t_ch] += cnt
            else:
                by_chap_fp[p_ch] += cnt
                by_chap_fn[t_ch] += cnt

    f1s = []
    for ch in set(list(by_chap_tp.keys()) + list(by_chap_fn.keys())):
        tp = by_chap_tp[ch]
        fp = by_chap_fp[ch]
        fn = by_chap_fn[ch]
        if tp + fn < 50:
            continue
        p = tp / (tp + fp) if (tp + fp) else 0
        r = tp / (tp + fn) if (tp + fn) else 0
        if p + r > 0:
            f1s.append(2 * p * r / (p + r))

    benchmark = {
        "train_period": "2017-2025",
        "test_period": "2026 (out-of-time)",
        "test_mentions_total": tot_test,
        "dictionary_expressions": len(emp_dict),
        "agent_expressions": len(agent_dict),
        "coverage_pct": round(100.0 * covered / tot_test, 2) if tot_test else 0,
        "exact_4char_acc_on_covered_pct": round(100.0 * exact_4 / covered, 2) if covered else 0,
        "exact_3char_acc_on_covered_pct": round(100.0 * exact_3 / covered, 2) if covered else 0,
        "chapter_acc_on_covered_pct": round(100.0 * exact_chap / covered, 2) if covered else 0,
        "chapter_macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else 0,
    }
    print("    BENCHMARK 2026 OUT-OF-TIME:", json.dumps(benchmark, ensure_ascii=False))

    # -----------------------------------------------------------------------
    # PASO B: Aplicar Normalizador + Codificador + UCOD (Vol. 2) a Diciembre 2025 vs 2026
    # -----------------------------------------------------------------------
    print("[3/4] Applying CIE-10 coder + WHO Vol.2 UCOD to Dec 1-22 (2025 vs 2026)...")
    dec_rows = con.execute("""
    SELECT
      CAST(ANIO AS INT) AS yr,
      DEPARTAMENTO_FALLECIMIENTO AS dep,
      EDAD, TIEMPO_EDAD, MUERTE_VIOLENTA,
      DEBIDO_CAUSA_A, CAUSA_A_CIEX,
      DEBIDO_CAUSA_B, CAUSA_B_CIEX,
      DEBIDO_CAUSA_C, CAUSA_C_CIEX,
      DEBIDO_CAUSA_D, CAUSA_D_CIEX,
      DEBIDO_CAUSA_E, CAUSA_E_CIEX,
      DEBIDO_CAUSA_F, CAUSA_F_CIEX
    FROM s
    WHERE ANIO IN ('2025','2026') AND MES='12' AND DAY(TRY_CAST(FECHA AS DATE)) BETWEEN 1 AND 22
    """).fetchall()

    uncoded_stats = Counter()
    unresolved_dec26 = Counter()
    unresolved_samples = defaultdict(list)

    raw_a_buckets = {2025: Counter(), 2026: Counter()}
    ucod_buckets = {2025: Counter(), 2026: Counter()}
    ucod_rules_26 = Counter()
    ucod_c3_counts = {2025: Counter(), 2026: Counter()}
    raw_garbage_26 = 0
    ucod_garbage_26 = 0
    dengue_raw_a_26 = 0
    dengue_ucod_26 = 0

    for row in dec_rows:
        yr = row[0]
        dep = row[1]
        mv = row[4] or ""
        pairs = [
            (row[5], row[6]),
            (row[7], row[8]),
            (row[9], row[10]),
            (row[11], row[12]),
            (row[13], row[14]),
            (row[15], row[16]),
        ]
        # Raw Causa A bucket
        raw_cA = clean_cie(pairs[0][1])
        raw_a_buckets[yr][classify_bucket_cie(raw_cA, mv)] += 1
        if yr == 2026:
            if not raw_cA or c3(raw_cA) in STRICT_TERMINAL_3CHAR or c3(raw_cA).startswith("R"):
                raw_garbage_26 += 1
            if c3(raw_cA) in ("A97", "A90", "A91"):
                dengue_raw_a_26 += 1

        # Complete coding for A..F
        filled_codes = []
        for idx, (txt, cie) in enumerate(pairs):
            cc = clean_cie(cie)
            nt = normalize_cause_text(txt)
            if cc:
                filled_codes.append(cc)
                if yr == 2026:
                    uncoded_stats["ALREADY_CODED"] += 1
            elif nt:
                pred, src, conf = predict_cie(nt)
                filled_codes.append(pred)
                if yr == 2026:
                    uncoded_stats[f"UNCODED_{src}"] += 1
                    if not pred:
                        unresolved_dec26[nt] += 1
                        if len(unresolved_samples[nt]) < 2:
                            ctx = " | ".join(
                                f"{chr(65+j)}:{normalize_cause_text(pairs[j][0])}[{clean_cie(pairs[j][1])}]"
                                for j in range(6) if pairs[j][0] or pairs[j][1]
                            )
                            unresolved_samples[nt].append(ctx[:180])
            else:
                filled_codes.append("")

        ucod, rule = select_ucod_who_vol2(filled_codes[:4], filled_codes[4:], mv)
        ucod_buckets[yr][classify_bucket_cie(ucod, mv)] += 1
        if ucod:
            ucod_c3_counts[yr][c3(ucod)] += 1
        if yr == 2026:
            ucod_rules_26[rule] += 1
            if not ucod or c3(ucod) in STRICT_TERMINAL_3CHAR or c3(ucod).startswith("R"):
                ucod_garbage_26 += 1
            if c3(ucod) in ("A97", "A90", "A91"):
                dengue_ucod_26 += 1

    # Save top unresolved strings of Dec 2026 for Specialist CIE-10 Agent
    residual_list = [
        {"norm_text": txt, "count_dec26": cnt, "sample_chains": unresolved_samples[txt]}
        for txt, cnt in unresolved_dec26.most_common(120)
    ]
    res_path = DATA_REF / "dec2026_residual_for_agent.json"
    with open(res_path, "w", encoding="utf-8") as f:
        json.dump(residual_list, f, ensure_ascii=False, indent=2)

    tot_uncoded_26 = sum(v for k, v in uncoded_stats.items() if k.startswith("UNCODED_"))
    resolved_uncoded_26 = sum(v for k, v in uncoded_stats.items() if k.startswith("UNCODED_") and k != "UNCODED_UNRESOLVED")
    pct_resolved_26 = round(100.0 * resolved_uncoded_26 / tot_uncoded_26, 2) if tot_uncoded_26 else 0

    print(f"    Dec 2026 uncoded mentions (1-22 dic): {tot_uncoded_26:,} | Resolved: {resolved_uncoded_26:,} ({pct_resolved_26}%)")
    print(f"    Breakdown: {dict(uncoded_stats)}")
    print(f"    Garbage/Ill-defined/Blank rate Dec 2026: Raw Causa A = {raw_garbage_26:,} ({100*raw_garbage_26/sum(ucod_buckets[2026].values()):.1f}%) -> After UCOD = {ucod_garbage_26:,} ({100*ucod_garbage_26/sum(ucod_buckets[2026].values()):.1f}%)")
    print(f"    Dengue Dec 1-22 2026: Raw Causa A = {dengue_raw_a_26} -> After UCOD (A-F + text) = {dengue_ucod_26} (+{dengue_ucod_26 - dengue_raw_a_26} recovered!)")

    # Build before/after comparison table
    all_bnames = sorted(
        set(list(raw_a_buckets[2026].keys()) + list(ucod_buckets[2026].keys())),
        key=lambda b: ucod_buckets[2026][b] - ucod_buckets[2025][b],
        reverse=True,
    )
    tot25 = sum(ucod_buckets[2025].values())
    tot26 = sum(ucod_buckets[2026].values())
    tot_delta = tot26 - tot25

    ucod_table = []
    print("\n=== BEFORE (RAW CAUSA A) vs AFTER (CIE-10 CODER + WHO VOL.2 UCOD), DEC 1-22 ===")
    for b in all_bnames:
        r25, r26 = raw_a_buckets[2025][b], raw_a_buckets[2026][b]
        u25, u26 = ucod_buckets[2025][b], ucod_buckets[2026][b]
        du = u26 - u25
        pct_u = round(100.0 * du / u25, 1) if u25 else 999.9
        sh_u = round(100.0 * du / tot_delta, 1) if tot_delta else 0.0
        ucod_table.append({
            "bucket": b,
            "raw_a_2025": r25, "raw_a_2026": r26, "raw_a_delta": r26 - r25,
            "ucod_2025": u25, "ucod_2026": u26, "ucod_delta": du,
            "ucod_pct_change": pct_u, "share_excess_pct": sh_u,
        })
        print(f"  {b:38s} | RawA 26:{r26:5d} | UCOD 25:{u25:5d} -> 26:{u26:5d} | Δ:{du:+5d} ({pct_u:+6.1f}%) | Share:{sh_u:5.1f}%")

    # Top UCOD 3-char deltas
    top_ucod_c3 = []
    for code3, c26 in ucod_c3_counts[2026].most_common(40):
        c25 = ucod_c3_counts[2025][code3]
        top_ucod_c3.append({"cie3": code3, "d25": c25, "d26": c26, "delta": c26 - c25, "pct": round(100.0*(c26-c25)/c25, 1) if c25 else 999.9})
    top_ucod_c3.sort(key=lambda x: x["delta"], reverse=True)

    out_payload = {
        "generated_for_window": "2026-12-01..2026-12-22 vs 2025-12-01..2025-12-22",
        "benchmark_out_of_time_2026": benchmark,
        "dec2026_coding_recovery": {
            "total_deaths_dec1_22_2026": tot26,
            "total_deaths_dec1_22_2025": tot25,
            "excess_deaths_dec1_22": tot_delta,
            "uncoded_mentions_dec26": tot_uncoded_26,
            "resolved_mentions_dec26": resolved_uncoded_26,
            "resolved_pct": pct_resolved_26,
            "breakdown": dict(uncoded_stats),
            "raw_a_garbage_or_blank_2026": raw_garbage_26,
            "raw_a_garbage_pct": round(100.0 * raw_garbage_26 / tot26, 1),
            "ucod_garbage_or_blank_2026": ucod_garbage_26,
            "ucod_garbage_pct": round(100.0 * ucod_garbage_26 / tot26, 1),
            "dengue_raw_a_2026": dengue_raw_a_26,
            "dengue_ucod_2026": dengue_ucod_26,
            "dengue_recovered_by_ucod": dengue_ucod_26 - dengue_raw_a_26,
            "unresolved_unique_count": len(unresolved_dec26),
        },
        "ucod_rules_applied_dec26": dict(ucod_rules_26.most_common()),
        "before_after_ucod_buckets": ucod_table,
        "top_ucod_cie3_deltas": top_ucod_c3[:20],
        "top_unresolved_residual_dec26": residual_list[:25],
    }

    out_json = WEB_DATA / "sinadef_cie10_ucod.json"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(out_payload, f, ensure_ascii=False, indent=2)
    print(f"[4/4] Saved: {out_json} and residual list: {res_path}")


if __name__ == "__main__":
    main()
