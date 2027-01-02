#!/usr/bin/env python3
"""Avisos hidrológicos oficiales del SENAMHI, relacionados con los municipios que nombran.

Lee la tabla pública https://senamhi.gob.bo/alertas2.php, la lista de avisos vigentes de la portada del SENAMHI (la tabla
se vacía al cambiar de mes o de año aunque queden avisos en vigor) y los PDF de cada aviso, extrae río y poblados y ubica cada poblado
en un municipio. TerraNava NO emite alertas: solo ordena las oficiales y enlaza el original.

Reglas:
  - un poblado se asigna solo si su nombre es el de un municipio del departamento o está en la lista revisada LUGARES;
    si no, queda en «sin_ubicar»: nunca se adivina;
  - si el nombre se repite en el departamento (SOLO_EN_RIO), además debe coincidir el río;
  - si la descarga o la lectura falla, el programa termina con error y no pisa el archivo anterior;
  - que un municipio no aparezca NO significa que no haya riesgo.

  python3 scripts/avisos_senamhi.py --salida avisos.json                # avisos vigentes
  python3 scripts/avisos_senamhi.py --todos --salida historico.json     # todos los de la tabla
Necesita pdftotext (poppler).
"""
import argparse, collections, datetime as dt, json, re, ssl, subprocess, sys, unicodedata, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
TABLA = "https://senamhi.gob.bo/alertas2.php"
VIGENTES = "https://senamhi.gob.bo/api/alertas/active-hydro-alerts"
COLORES = {11: "AMARILLO", 12: "NARANJA", 13: "ROJO"}      # los mismos códigos que usa la portada del SENAMHI
PDF = "https://senamhi.gob.bo/pdf_alertas/alerta_{}.pdf"
BOLIVIA = dt.timezone(dt.timedelta(hours=-4))
NIVELES = {"AMARILLO": 1, "NARANJA": 2, "ROJO": 3}
DEPS = ["Beni", "Chuquisaca", "Cochabamba", "La Paz", "Oruro", "Pando", "Potosí", "Santa Cruz", "Tarija"]
# Poblado del aviso → municipio de TerraNava. Lista cerrada y revisada a mano: el emparejamiento automático por nombre de lugar
# daba errores graves (Iñapari en Bella Flor, San Cristóbal en Cocapata), así que no se usa. Ante la duda, no se añade.
LUGARES = {
    "Beni": {"rurrenabaque": "puerto menor de rurrenabaque", "santa rosa de yacuma": "santa rosa", "puerto almacen": "trinidad"},
    "Chuquisaca": {"chuquisaca ciudad": "sucre", "chuqui chuqui": "sucre", "potolo": "sucre", "quilla quilla": "sucre",
                   "villa alcala": "alcala", "san pablo de huacareta": "huacareta", "villar": "el villar", "ravelo": "Potosí/ravelo"},
    "Cochabamba": {"cochabamba ciudad": "cochabamba", "bulo bulo": "entre rios", "ivirgarzama": "puerto villarroel",
                   "valle sacta": "puerto villarroel", "independencia": "ayopaya", "eterazama": "villa tunari"},
    "La Paz": {"zongo": "nuestra senora de la paz", "irpavi": "nuestra senora de la paz", "achumani": "nuestra senora de la paz",
               "palos blanco": "palos blancos", "mayaya": "teoponte", "san andres de machaca": "la marka san andres de machaca"},
    "Pando": {"cobija ciudad": "cobija", "el sena": "sena"},
    "Potosí": {"tarapaya": "potosi", "tumusla": "cotagaita"},
    "Santa Cruz": {"abapo": "cabezas", "charagua": "charagua autonomia guarani charagua iyambae", "okinawa": "okinawa uno",
                   "ascension de guarayos": "ascencion de guarayos", "san juan de yapacani": "san juan", "villa yapacani": "yapacani",
                   "san german": "yapacani", "santa rosa del sara": "santa rosa", "hardeman": "san pedro",
                   "bulo bulo": "Cochabamba/entre rios"},
    "Tarija": {"ibibobo": "villa montes", "salinas": "entre rios", "los naranjos": "entre rios"},
}
# 50 poblados revisados el 30-12-2026, con la capa de comunidades del SENAMHI, los asientos electorales del OEP y OpenStreetMap.
REVISADOS_2026_12 = {
    "Beni": {"gundonovia": "loreto", "el peru": "santa ana", "san lorenzo de moxos": "san ignacio", "san pablo": "san andres",
             "santa ana de yacuma": "santa ana", "camiaco": "loreto"},
    "Chuquisaca": {"puente chaunaca": "sucre", "wancarani": "azurduy", "duraznal": "azurduy", "palca grande": "camargo",
                   "surima": "sucre"},
    "Cochabamba": {"puerto san francisco": "villa tunari", "san cristobal": "villa tunari", "incacasani": "cocapata",
                   "maravillas": "cocapata", "villa el carmen": "cocapata", "puerto grethel": "Santa Cruz/yapacani"},
    "La Paz": {"plan autopista": "nuestra senora de la paz", "cahua": "nuestra senora de la paz",
               "apana": "nuestra senora de la paz", "farinas": "nuestra senora de la paz", "chima": "tipuani",
               "bartolo": "tipuani", "angosto quercano": "mapiri", "palomar": "mecapaca", "huayhuasi": "mecapaca",
               "huayhuasi comunidades": "mecapaca", "aruntaya": "nuestra senora de la paz"},
    "Oruro": {"centro berlin": "escara", "puente aroma": "toledo", "santuario quillacas": "santuario de quillacas"},
    "Pando": {"soverania bella vista": "filadelfia", "soberania bella vista": "filadelfia", "teduzara": "santa rosa",
              "victoria": "puerto rico", "chive": "filadelfia"},
    "Potosí": {"chuquiago": "tupiza", "yura": "tioc jatun ayllu yura", "san pablo de lipez": "san pablo"},
    "Santa Cruz": {"san juan campo victoria": "yapacani", "avaroa molle": "yapacani", "villa rosario": "yapacani",
                   "la angostura": "el torno", "juntas": "gutierrez autonomia indigena kereimba iyaambae"},
    "Tarija": {"san mateo": "tarija", "monte sur": "tarija", "san telmo": "padcaya", "san josesito": "entre rios",
               "los pozos": "bermejo", "la esmeralda": "villa montes", "la victoria": "villa montes", "el molino": "el puente"},
}
for _dep, _lugares in REVISADOS_2026_12.items():
    LUGARES.setdefault(_dep, {}).update(_lugares)
# Nombres que se repiten dentro del departamento: solo se ubican si el aviso nombra también este río.
SOLO_EN_RIO = {
    "Beni": {"gundonovia": "isiboro", "san pablo": "san pablo"},
    "Chuquisaca": {"duraznal": "pilcomayo"},
    "Cochabamba": {"san cristobal": "isiboro"},
    "La Paz": {"huayhuasi": "la paz", "huayhuasi comunidades": "la paz"},
    "Potosí": {"yura": "yura"},
    "Santa Cruz": {"villa rosario": "ichilo"},
    "Tarija": {"la victoria": "pilcomayo"},
}


def norm(s):
    s = unicodedata.normalize("NFD", s.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


def bajar(url):
    pet = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lector de avisos publicos)"})
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    with urllib.request.urlopen(pet, timeout=60, context=ctx) as r:
        return r.read()


def leer_tabla(html):
    filas = re.findall(r"<td>(\d{4}-\d\d-\d\d [\d:]+)</td>\s*<td>([\d-]+)</td>\s*<td>([\d-]+)</td>\s*<td>([^<]+)</td>\s*"
                       r"<td>([^<]*)</td>.*?alerta_(\d+)\.pdf", html, re.S)
    if not filas and "No se emitieron avisos" in html:
        return []
    if not filas:
        raise SystemExit("La tabla del SENAMHI no se pudo leer (¿cambió la página?). No se escribe nada.")
    avisos = []
    for pub, ini, fin, titulo, nivel, n in filas:
        nivel = nivel.strip().upper()
        if nivel not in NIVELES:
            raise SystemExit(f"Nivel desconocido «{nivel}» en el aviso {n}. No se escribe nada.")
        avisos.append(aviso(n, titulo, nivel, pub, ini, fin))
    return avisos


def aviso(n, titulo, nivel, pub, ini, fin):
    num = re.search(r"N\W*\s*([\d/]+)", titulo)
    return {"id": int(n), "numero": num.group(1) if num else titulo.strip(), "nivel": nivel, "publicado": pub,
            "inicio": ini, "fin": fin, "pdf": PDF.format(n)}


def leer_vigentes(crudo):
    """Avisos en vigor según la portada del SENAMHI. Si el formato cambia, se detiene: no se adivina."""
    try:
        d = json.loads(crudo)
        lista = d["data"]["data"]
        if d["success"] is not True or d["data"]["success"] is not True or len(lista) != d["data"]["total"]:
            raise ValueError("respuesta incompleta")
        return [aviso(a["id"], a["titulo"], COLORES[int(a["color"])], a["hora"], a["fecha"], a["fechaf"]) for a in lista]
    except (ValueError, KeyError, TypeError) as e:
        raise SystemExit(f"La lista de avisos vigentes del SENAMHI no se pudo leer ({e!r}). No se escribe nada.")


def unir(tabla, vigentes):
    """Todos los de la tabla más los vigentes que la tabla ya no enseña."""
    ids = {a["id"] for a in tabla}
    return sorted(tabla + [a for a in vigentes if a["id"] not in ids], key=lambda a: a["publicado"], reverse=True)


MEMBRETE = re.compile(r"MINISTERIO|SERVICIO NACIONAL DE|Calle Reyes|E-mail|La Paz\s*[–-]\s*Bolivia|^\s*SENAMHI,|DIRECCI[ÓO]N DE HIDRO|"
                      r"UNIDAD DE PRON|SENAMHI\s*[–-]\s*BOLIVIA", re.I)
CORTE = re.compile(r"DEFINICI[ÓO]N DE LA ALERTA", re.I)
GENERICO = re.compile(r"^(las |los |otras? |otros |demas )?(comunidades?|poblados?|poblaciones|poblacion|zonas?|areas?|localidades|"
                      r"sectores|afluentes|cercan[oa]s?|aledan[oa]s?|cabecera|cuenca|adyacentes)\b.*")


def tramos(texto):
    """[(departamento, río, [poblados])] en el orden del aviso."""
    texto = CORTE.split(texto)[0]
    lineas = [l.strip() for l in texto.splitlines() if l.strip() and not MEMBRETE.search(l)]
    marcado = re.sub(r"\s+", " ", " ".join(lineas))
    dep, fuera = None, []
    for trozo in re.split(r"(?=✓|➢|\bDepartamentos? de )|\bDEL \d+ AL ", marcado):
        d = re.search(r"Departamentos? de(?:l)? ([^(:]+)", trozo)
        if d:
            c = [x for x in DEPS if norm(d.group(1)).startswith(norm(x))]
            dep = c[0] if c else None
        if not trozo.startswith("➢"):
            continue
        rio = re.split(r",| y afluentes| ascensos| crecidas|\.", trozo[1:].strip())[0].strip()
        m = re.search(r"(?:poblados?|poblaci[oó]n(?:es)?|comunidades|localidades)\s*(?:cercan[oa]s\s*)?(?:como|de|:)\s*:?\s*(.+)$", trozo)
        pobl = []
        if not rio:
            continue
        if m:
            lista = re.sub(r"\([^)]*\)", " ", m.group(1)).split(". ")[0].rstrip(". ")
            for p in re.split(r",|;| y (?=[A-ZÁÉÍÓÚÑ])| y (?=(?:comunidades|poblados|poblaciones|zonas|áreas))", lista):
                p = re.sub(r"^(?:y|e|de|las?|los)\s+(?=[A-ZÁÉÍÓÚÑ])", "", re.sub(r"\s*(?:y poblad\w+ )?cercan[oa]s?$", "", p.strip(" .:")))
                if p and not GENERICO.match(norm(p)) and p[0].isupper():
                    pobl.append(p)
        fuera.append((dep, rio, pobl))
    return fuera


class Ubicador:
    def __init__(self):
        self.info, self.nombres = {}, collections.defaultdict(set)
        propio = Path(__file__).resolve().with_name("municipios.json")      # copia ligera del repositorio de datos abiertos
        if propio.exists():
            lista = json.load(open(propio))
        else:
            lista = [[p["territory_id"], p["municipio"], p["departamento"]] for p in
                     (f["properties"] for f in json.load(open(RAIZ / "web/algoritmo/alerta/municipios_ivh.geojson"))["features"])]
        for tid, mun, dep in lista:
            self.info[tid] = (mun, dep)
            self.nombres[(dep, norm(mun))].add(tid)
        for dep, d in LUGARES.items():
            for lugar, destino in d.items():
                assert len(self.nombres.get(self._clave(dep, destino), ())) == 1, (dep, lugar, destino)
        for dep, d in SOLO_EN_RIO.items():
            assert set(d) <= set(LUGARES.get(dep, {})), (dep, d)

    @staticmethod
    def _clave(dep, destino):
        return tuple(destino.split("/")) if "/" in destino else (dep, destino)

    def ubicar(self, dep, pobl, rio=""):
        n = norm(pobl)
        cauce = SOLO_EN_RIO.get(dep, {}).get(n)
        if cauce and not re.search(rf"\b{cauce}\b", norm(rio)):
            return None
        c = self.nombres.get(self._clave(dep, LUGARES.get(dep, {}).get(n, n)), ())
        return next(iter(c)) if len(c) == 1 else None


def armar(avisos, textos, ub):
    muni = {}
    for a in avisos:
        a["tramos"], a["sin_ubicar"] = [], []
        for dep, rio, pobl in tramos(textos[a["id"]]):
            t = {"departamento": dep, "rio": rio, "poblados": pobl, "municipios": []}
            for p in pobl:
                tid = ub.ubicar(dep, p, rio)
                if tid is None:
                    a["sin_ubicar"].append({"poblado": p, "departamento": dep, "rio": rio}); continue
                if tid not in t["municipios"]:
                    t["municipios"].append(tid)
                m = muni.setdefault(tid, {"municipio": ub.info[tid][0], "departamento": ub.info[tid][1], "nivel": a["nivel"], "avisos": []})
                if NIVELES[a["nivel"]] > NIVELES[m["nivel"]]:
                    m["nivel"] = a["nivel"]
                m["avisos"].append({"id": a["id"], "nivel": a["nivel"], "rio": rio, "poblado": p})
            a["tramos"].append(t)
        if not a["tramos"]:
            a["lectura"] = "No se pudo leer el detalle de este aviso: consulte la página del SENAMHI."
    return muni


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--salida", required=True); ap.add_argument("--todos", action="store_true")
    ap.add_argument("--cache", default=str(Path.home() / ".cache/terranava/senamhi"))
    o = ap.parse_args()
    cache = Path(o.cache); cache.mkdir(parents=True, exist_ok=True)
    ahora = dt.datetime.now(BOLIVIA); hoy = ahora.date().isoformat()
    tabla = unir(leer_tabla(bajar(TABLA).decode("utf-8", "ignore")), leer_vigentes(bajar(VIGENTES)))
    avisos = tabla if o.todos else [a for a in tabla if a["inicio"] <= hoy <= a["fin"]]

    def texto(a):
        f = cache / f"alerta_{a['id']}.pdf"
        if not f.exists():
            try:
                d = bajar(a["pdf"])
            except urllib.error.HTTPError as e:
                if e.code == 404:      # enlace roto en el SENAMHI: el aviso se muestra sin detalle
                    return a["id"], ""
                raise
            if not d.startswith(b"%PDF"):
                raise SystemExit(f"El PDF {a['id']} no se pudo bajar. No se escribe nada.")
            f.write_bytes(d)
        return a["id"], subprocess.run(["pdftotext", "-layout", str(f), "-"], capture_output=True, check=True, text=True).stdout
    with ThreadPoolExecutor(4) as ex:
        textos = dict(ex.map(texto, avisos))
    muni = armar(avisos, textos, Ubicador())
    sal = {"consultado": ahora.isoformat(timespec="minutes"), "fuente": "SENAMHI Bolivia", "fuente_url": TABLA,
           "ultimo_aviso_publicado": max((a["publicado"] for a in tabla), default=None),
           "aviso": "TerraNava no emite alertas. Que un municipio no figure no significa que no haya riesgo. Vale siempre el PDF oficial.",
           "avisos": avisos, "municipios": dict(sorted(muni.items()))}
    tmp = Path(o.salida + ".tmp"); tmp.write_text(json.dumps(sal, ensure_ascii=False, indent=1)); tmp.rename(o.salida)
    n = sum(len(t["poblados"]) for a in avisos for t in a["tramos"]); s = sum(len(a["sin_ubicar"]) for a in avisos)
    print(f"{len(avisos)} avisos, {len(muni)} municipios, {n} menciones de poblados, {s} sin ubicar", file=sys.stderr)


if __name__ == "__main__":
    main()
