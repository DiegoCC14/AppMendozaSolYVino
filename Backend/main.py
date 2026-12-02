"""Orquesta los scrapers y consolida las noticias relevantes."""

from __future__ import annotations

import json
import importlib
import sys
import tempfile
from pathlib import Path

import serviceIA


BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
DATA_FILE = BASE_DIR / "data.json"
PROCESSED_DATA_FILE = BASE_DIR / "data_procesados.json"

# Se conserva el orden que ya utilizaba el orquestador.
SOURCES = (
    ("Scrapers/mendoza-ciudad.py", "Actividades/mendoza-ciudad.json"),
    ("Scrapers/guaymallen.py", "Actividades/guaymallen.json"),
    ("Scrapers/godoy-cruz.py", "Actividades/godoy-cruz.json"),
    ("Scrapers/diario-el-sol.py", "Actividades/diario-el-sol.json"),
    ("Scrapers/diario-mendoza.py", "Actividades/diario-mendoza.json"),
    ("Scrapers/diario-uno.py", "Actividades/diario-uno.json"),
)

JSON_LIST_KEYS = ("noticias", "data", "items", "results")
def cargar_configuracion():
    """Lee y valida la política de reintentos requerida por el proyecto."""
    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as archivo:
            config = json.load(archivo)
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"No se pudo leer {CONFIG_FILE.name}: {error}") from error

    if not isinstance(config, dict):
        raise ValueError(f"{CONFIG_FILE.name} debe contener un objeto JSON.")

    reintentos = config.get("reintentos")
    if type(reintentos) is not int or reintentos < 0:
        raise ValueError(
            f"{CONFIG_FILE.name}: 'reintentos' debe ser un entero no negativo."
        )
    return reintentos


def cargar_registros(ruta):
    """Carga una lista de registros, aceptando los envoltorios existentes."""
    with ruta.open("r", encoding="utf-8") as archivo:
        contenido = json.load(archivo)

    if isinstance(contenido, list):
        return contenido
    if isinstance(contenido, dict):
        for clave in JSON_LIST_KEYS:
            registros = contenido.get(clave)
            if isinstance(registros, list):
                return registros
        return [contenido]
    raise ValueError(f"Formato JSON no válido en {ruta.name}: se esperaba objeto o lista.")


def obtener_titulo(registro):
    if not isinstance(registro, dict):
        return ""
    for campo in ("titulo", "Título", "Titulo", "title"):
        valor = registro.get(campo)
        if isinstance(valor, str) and valor.strip():
            return " ".join(valor.split())
    return ""


def claves_identidad(registro):
    """Usa el enlace como identidad y conserva el título como respaldo."""
    if not isinstance(registro, dict):
        return set()
    identidades = set()
    enlace = registro.get("link")
    if isinstance(enlace, str) and enlace.strip():
        identidades.add(("link", enlace.strip().rstrip("/").casefold()))
    titulo = obtener_titulo(registro)
    if titulo:
        identidades.add(("titulo", titulo.casefold()))
    return identidades


def clave_principal_identidad(registro):
    """Prioriza el enlace y usa el título como respaldo para enlazar registros."""
    identidades = claves_identidad(registro)
    for tipo in ("link", "titulo"):
        for clave in identidades:
            if clave[0] == tipo:
                return clave
    return None


def ejecutar_scraper(script_relativo, reintentos):
    """Ejecuta una fuente aislada; devuelve False si agotó sus reintentos."""
    ruta_script = BASE_DIR / script_relativo
    total_intentos = reintentos + 1

    for intento in range(1, total_intentos + 1):
        try:
            print(f"Ejecutando {script_relativo} (intento {intento}/{total_intentos})...")
            nombre_modulo = f"Scrapers.{ruta_script.stem}"
            modulo = importlib.import_module(nombre_modulo)
            ejecutar = getattr(modulo, "main", None)
            if not callable(ejecutar):
                raise AttributeError(
                    f"El scraper {script_relativo} no define una función main()."
                )
            ejecutar()
            print(f"{script_relativo}: finalizado correctamente.")
            return True
        except Exception as error:
            print(f"{script_relativo}: falló el intento {intento}: {error}", file=sys.stderr)

    print(
        f"{script_relativo}: se agotaron los {reintentos} reintentos adicionales; "
        "se continúa con las demás fuentes.",
        file=sys.stderr,
    )
    return False


def recolectar_nuevos_registros(reintentos):
    """Ejecuta las fuentes y toma datos solo de scrapers exitosos."""
    nuevos = []
    exitosos = set()
    salidas_anteriores = {}
    for _, salida in SOURCES:
        ruta = BASE_DIR / salida
        try:
            stat = ruta.stat()
            salidas_anteriores[salida] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            salidas_anteriores[salida] = None

    for script, salida in SOURCES:
        if ejecutar_scraper(script, reintentos):
            ruta = BASE_DIR / salida
            try:
                stat = ruta.stat()
                firma_actual = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                firma_actual = None
            if firma_actual is not None and firma_actual != salidas_anteriores[salida]:
                exitosos.add(salida)
            else:
                print(f"Advertencia: {salida} no se actualizó; se omite.", file=sys.stderr)

    for _, salida in SOURCES:
        if salida not in exitosos:
            continue
        ruta = BASE_DIR / salida
        if not ruta.is_file():
            print(f"Advertencia: {salida} no fue generado; se omite.", file=sys.stderr)
            continue
        try:
            nuevos.extend(cargar_registros(ruta))
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Advertencia: no se pudo leer {salida}: {error}", file=sys.stderr)
    return nuevos


def combinar_registros(originales, nuevos):
    """Combina sin duplicados, manteniendo el título como clave de respaldo."""
    resultado = list(originales)
    identidades = set()
    for registro in resultado:
        identidades.update(claves_identidad(registro))

    agregados = 0
    for registro in nuevos:
        claves = claves_identidad(registro)
        if claves and not claves.isdisjoint(identidades):
            continue
        resultado.append(registro)
        identidades.update(claves)
        agregados += 1
    return resultado, agregados


def sincronizar_data_final(originales, relevantes):
    """Actualiza con IA las coincidencias y agrega relevantes que aún no existan."""
    resultado = [dict(registro) if isinstance(registro, dict) else registro for registro in originales]
    indices_por_identidad = {}
    for indice, registro in enumerate(resultado):
        identidad = clave_principal_identidad(registro)
        if identidad is not None:
            indices_por_identidad.setdefault(identidad, []).append(indice)

    agregados = 0
    actualizados = 0
    for registro in relevantes:
        identidad = clave_principal_identidad(registro)
        indices = indices_por_identidad.get(identidad, [])
        if indices:
            for indice in indices:
                anterior = resultado[indice]
                if not isinstance(anterior, dict):
                    continue
                cambios = {campo: valor for campo, valor in registro.items() if campo not in anterior}
                cambios.update({
                    campo: registro[campo]
                    for campo in serviceIA.CAMPOS_CLASIFICACION
                    if campo in registro
                })
                if cambios:
                    anterior.update(cambios)
                    actualizados += 1
            continue

        resultado.append(registro)
        if identidad is not None:
            indices_por_identidad.setdefault(identidad, []).append(len(resultado) - 1)
        agregados += 1
    return resultado, agregados, actualizados


def guardar_json_atomico(ruta, registros):
    """Escribe y valida el JSON temporal antes de reemplazar el archivo final."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=ruta.parent,
            prefix=f".{ruta.name}.", suffix=".tmp", delete=False,
        ) as archivo:
            temporal = Path(archivo.name)
            json.dump(registros, archivo, ensure_ascii=False, indent=2)
            archivo.write("\n")
        with temporal.open("r", encoding="utf-8") as archivo:
            json.load(archivo)
        temporal.replace(ruta)
    finally:
        if temporal is not None and temporal.exists():
            temporal.unlink()


def ejecutar_flujo():
    """Clasifica registros nuevos, archiva todos los resultados y guarda los relevantes."""
    originales = cargar_registros(DATA_FILE) if DATA_FILE.exists() else []
    procesados = (
        cargar_registros(PROCESSED_DATA_FILE)
        if PROCESSED_DATA_FILE.exists()
        else []
    )

    # Conserva en el archivo de control los registros finales que ya ten?an IA.
    clasificados_existentes = [
        registro for registro in originales
        if serviceIA.tiene_atributos_ia(registro)
    ]
    procesados, semilla_agregada = combinar_registros(
        procesados,
        clasificados_existentes,
    )

    reintentos = cargar_configuracion()
    recolectados = recolectar_nuevos_registros(reintentos)

    conocidos, _ = combinar_registros(procesados, originales)
    acumulado, _ = combinar_registros(conocidos, recolectados)
    pendientes = acumulado[len(conocidos):]

    clasificados_nuevos, errores_ia = serviceIA.clasificar_registros(pendientes)
    procesados, nuevos_procesados = combinar_registros(procesados, clasificados_nuevos)

    # El archivo de control conserva tambi?n las noticias que la IA rechaz?.
    relevantes = [registro for registro in procesados if serviceIA.es_relevante(registro)]
    consolidados, agregados, actualizados = sincronizar_data_final(originales, relevantes)

    # Persistir primero el archivo de control permite recuperar data.json si
    # el proceso se interrumpe entre ambos guardados.
    if semilla_agregada or nuevos_procesados:
        guardar_json_atomico(PROCESSED_DATA_FILE, procesados)
    if agregados or actualizados:
        guardar_json_atomico(DATA_FILE, consolidados)

    print("\nProceso finalizado.")
    print(f"Registros recolectados: {len(recolectados)}")
    print(f"Registros nuevos procesados por IA: {nuevos_procesados}")
    print(f"Registros nuevos agregados a {DATA_FILE.name}: {agregados}")
    print(f"Registros existentes actualizados con IA: {actualizados}")
    print(f"Errores de clasificaci?n IA: {errores_ia}")
    print(f"Total de registros procesados: {len(procesados)}")
    print(f"Total de registros en {DATA_FILE.name}: {len(consolidados)}")
    if semilla_agregada or nuevos_procesados:
        print(f"Archivo de control actualizado: {PROCESSED_DATA_FILE}")

def clasificar_archivo(ruta):
    """Mantiene el modo CLI que clasifica un JSON sin modificar data.json."""
    registros = cargar_registros(Path(ruta))
    resultados, errores = serviceIA.clasificar_registros(registros)
    if errores:
        print(f"Registros con error de clasificación: {errores}", file=sys.stderr)
    print(json.dumps(resultados, ensure_ascii=False, indent=2))


def main():
    try:
        if len(sys.argv) > 1:
            clasificar_archivo(sys.argv[1])
        else:
            ejecutar_flujo()
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
