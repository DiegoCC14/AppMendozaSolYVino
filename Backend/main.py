"""Orquesta los scrapers y consolida las noticias relevantes."""

from __future__ import annotations

import json
import importlib
import re
import sys
import tempfile
from datetime import date, datetime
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


def fechas_de_actividad(registro):
    """Lee fechas ISO sin inferir fechas que no estén en los datos."""
    valores = registro.get("fechasActividad")
    if not isinstance(valores, list):
        valores = []
    legado = registro.get("fecha_actividad")
    if isinstance(legado, str):
        valores = [*valores, *re.findall(r"\b\d{4}-\d{2}-\d{2}\b", legado)]
    fechas = []
    for valor in valores:
        if not isinstance(valor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
            continue
        try:
            datetime.strptime(valor, "%Y-%m-%d")
        except ValueError:
            continue
        if valor not in fechas:
            fechas.append(valor)
    return fechas


def fecha_caducidad(registro):
    valor = registro.get("fechaCaducidadActividad")
    if isinstance(valor, str):
        try:
            return date.fromisoformat(valor)
        except ValueError:
            pass
    fechas = fechas_de_actividad(registro)
    return date.fromisoformat(max(fechas)) if fechas else None


def fecha_proxima_actividad(registro, fecha_actual):
    """Devuelve la fecha futura más próxima de esta actividad."""
    fechas = [
        date.fromisoformat(valor)
        for valor in fechas_de_actividad(registro)
        if date.fromisoformat(valor) >= fecha_actual
    ]
    if fechas:
        return min(fechas)
    caducidad = fecha_caducidad(registro)
    return caducidad if caducidad is not None and caducidad >= fecha_actual else None


def bonus_cercania_fecha(fecha_proxima, fecha_actual):
    """Aporta urgencia temporal sin superar el peso de atractivo alto."""
    dias = (fecha_proxima - fecha_actual).days
    if dias <= 1:
        return 12
    if dias <= 3:
        return 9
    if dias <= 7:
        return 6
    if dias <= 14:
        return 3
    return 0


def normalizar_noticia(registro):
    """Añade los campos del nuevo flujo sin quitar ningún campo del JSON actual."""
    if not isinstance(registro, dict):
        return registro
    resultado = dict(registro)
    if "esActividad" not in resultado and type(resultado.get("es_actividad")) is bool:
        resultado["esActividad"] = resultado["es_actividad"]
    if type(resultado.get("es_actividad")) is bool:
        resultado["esActividad"] = resultado["es_actividad"]
    if type(resultado.get("esActividad")) is not bool:
        resultado["esActividad"] = False
    if type(resultado.get("es_actividad")) is not bool:
        resultado["es_actividad"] = resultado["esActividad"]
    if type(resultado.get("es_garrafa_social")) is not bool:
        resultado["es_garrafa_social"] = False
    if resultado.get("vigente") is not True and resultado.get("vigente") is not False:
        resultado["vigente"] = None
    if resultado.get("fecha_actividad") is not None and not isinstance(
        resultado.get("fecha_actividad"), str
    ):
        resultado["fecha_actividad"] = None
    if not isinstance(resultado.get("titulo"), str):
        resultado["titulo"] = obtener_titulo(resultado)
    resultado["fechasActividad"] = fechas_de_actividad(resultado)
    caducidad = fecha_caducidad(resultado)
    if caducidad is not None:
        resultado["fechaCaducidadActividad"] = caducidad.isoformat()
    else:
        resultado["fechaCaducidadActividad"] = None
    if resultado.get("status") not in (
        serviceIA.STATUS_SIN_CATEGORIZAR,
        serviceIA.STATUS_CATEGORIZADO,
    ):
        resultado["status"] = (
            serviceIA.STATUS_CATEGORIZADO
            if serviceIA.tiene_atributos_ia(resultado)
            else serviceIA.STATUS_SIN_CATEGORIZAR
        )
    if type(resultado.get("orden")) is not int:
        resultado["orden"] = 0
    if not isinstance(resultado.get("resumen"), str):
        resultado["resumen"] = ""
    return resultado


def noticia_sin_categorizar(registro):
    """Conserva la entrada y usa defaults tipados hasta una categorización válida."""
    resultado = dict(registro) if isinstance(registro, dict) else {}
    resultado["titulo"] = obtener_titulo(resultado)
    resultado["es_actividad"] = False
    resultado["es_garrafa_social"] = False
    resultado["vigente"] = None
    resultado["fecha_actividad"] = None
    resultado["esActividad"] = False
    resultado["fechaCaducidadActividad"] = None
    resultado["fechasActividad"] = []
    resultado["resumen"] = ""
    resultado["status"] = serviceIA.STATUS_SIN_CATEGORIZAR
    resultado["orden"] = 0
    return resultado


def ordenar_registros_finales(registros, fecha_actual, aplicar_orden_ia):
    """Fecha próxima primero; atractivo para jóvenes/familias desempata."""
    normalizados = [normalizar_noticia(registro) for registro in registros]
    candidatos = []
    caducados = []
    restantes = []
    for indice, noticia in enumerate(normalizados):
        caducidad = fecha_caducidad(noticia) if isinstance(noticia, dict) else None
        if caducidad is not None and caducidad < fecha_actual:
            caducados.append((caducidad, indice, noticia))
        elif (
            isinstance(noticia, dict)
            and noticia.get("status") == serviceIA.STATUS_CATEGORIZADO
            and noticia.get("esActividad") is True
        ):
            proxima = fecha_proxima_actividad(noticia, fecha_actual)
            if caducidad is not None and proxima is not None:
                candidatos.append((proxima, indice, noticia))
            else:
                restantes.append(noticia)
        else:
            restantes.append(noticia)

    intereses = [0] * len(candidatos)
    if aplicar_orden_ia and candidatos:
        print(
                f"[IA][interes] puntuando {len(candidatos)} actividades vigentes; "
                "atractivo juvenil y presencial tiene mayor peso que fecha."
        )
        entradas_ia = [
            {
                **noticia,
                "fechaProximaActividad": proxima.isoformat(),
            }
            for proxima, _, noticia in candidatos
        ]
        try:
            intereses = serviceIA.interes_noticias(entradas_ia)
            print("[IA][interes] puntuaciones recibidas; se calcula atractivo × 4 + bonus de fecha.")
        except Exception as error:
            print(
                f"No se pudo puntuar el atractivo; se conserva el orden por fecha: {error}",
                file=sys.stderr,
            )
    elif aplicar_orden_ia:
        print("[IA][interes] no hay actividades vigentes candidatas para puntuar.")
    puntuados = []
    for posicion, (proxima, indice, noticia) in enumerate(candidatos):
        bonus_fecha = bonus_cercania_fecha(proxima, fecha_actual)
        prioridad = intereses[posicion] * 4 + bonus_fecha
        puntuados.append((prioridad, intereses[posicion], proxima, indice, noticia))
    puntuados.sort(key=lambda elemento: (-elemento[0], -elemento[1], elemento[2], elemento[3]))
    if puntuados:
        print("[orden] prioridad = atractivo × 4 + bonus por cercanía de fecha:")
        for prioridad, interes, proxima, _, noticia in puntuados[:5]:
            bonus_fecha = prioridad - interes * 4
            print(
                f"[orden] total={prioridad} (atractivo={interes}/100, "
                f"fecha=+{bonus_fecha}, próxima={proxima.isoformat()}): "
                f"{obtener_titulo(noticia)[:100]}"
            )
    caducados.sort(key=lambda elemento: (elemento[0], elemento[1]))
    resultado = (
        [elemento[4] for elemento in puntuados]
        + restantes
        + [elemento[2] for elemento in caducados]
    )
    for orden, noticia in enumerate(resultado, start=1):
        if isinstance(noticia, dict):
            noticia["orden"] = orden
    return resultado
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
                    for campo in (*serviceIA.CAMPOS_CLASIFICACION,
                                  "esActividad", "fechaCaducidadActividad",
                                  "fechasActividad", "status", "orden")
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
    """Ordena caducadas, categoriza noticias nuevas y prioriza las vigentes."""
    originales_sin_normalizar = cargar_registros(DATA_FILE) if DATA_FILE.exists() else []
    procesados_sin_normalizar = (
        cargar_registros(PROCESSED_DATA_FILE)
        if PROCESSED_DATA_FILE.exists()
        else []
    )

    # Conserva en el archivo de control los registros finales que ya ten?an IA.
    originales = [normalizar_noticia(registro) for registro in originales_sin_normalizar]
    procesados = [normalizar_noticia(registro) for registro in procesados_sin_normalizar]
    clasificados_existentes = [registro for registro in originales
                               if serviceIA.tiene_atributos_ia(registro)]
    procesados, semilla_agregada = combinar_registros(
        procesados,
        clasificados_existentes,
    )

    reintentos = cargar_configuracion()
    recolectados = recolectar_nuevos_registros(reintentos)

    conocidos, _ = combinar_registros(procesados, originales)
    acumulado, _ = combinar_registros(conocidos, recolectados)
    pendientes = [
        registro for registro in procesados
        if isinstance(registro, dict)
        and registro.get("status") == serviceIA.STATUS_SIN_CATEGORIZAR
    ]
    nuevas_desde_scrapers = acumulado[len(conocidos):]
    identidades_nuevas = set()
    for registro in nuevas_desde_scrapers:
        identidades_nuevas.update(claves_identidad(registro))
    pendientes.extend(nuevas_desde_scrapers)
    pendientes, _ = combinar_registros([], pendientes)

    clasificados_nuevos = []
    nuevas_categorizadas = False
    sin_categorizar_nuevos = []
    errores_ia = 0
    for registro in pendientes:
        try:
            categoria = serviceIA.categorizar_noticia(registro)
            clasificados_nuevos.append({**registro, **categoria})
            if not claves_identidad(registro).isdisjoint(identidades_nuevas):
                nuevas_categorizadas = True
            print(f"Categorizada individualmente: {obtener_titulo(registro)[:100]}")
        except Exception as error:
            errores_ia += 1
            sin_categorizar_nuevos.append(noticia_sin_categorizar(registro))
            print(
                f"No se pudo categorizar '{obtener_titulo(registro)[:100]}': {error}",
                file=sys.stderr,
            )
    nuevos_procesados = 0
    for clasificado in clasificados_nuevos:
        claves = claves_identidad(clasificado)
        indice_existente = next(
            (indice for indice, previo in enumerate(procesados)
             if claves and not claves.isdisjoint(claves_identidad(previo))),
            None,
        )
        if indice_existente is None:
            procesados.append(clasificado)
            nuevos_procesados += 1
        else:
            procesados[indice_existente] = {
                **procesados[indice_existente],
                **clasificado,
            }
    procesados, fallidos_nuevos = combinar_registros(
        procesados, sin_categorizar_nuevos
    )
    nuevos_procesados += fallidos_nuevos

    # El archivo de control conserva toda categor?a, incluso noticias no relevantes.
    relevantes = [registro for registro in procesados if serviceIA.es_relevante(registro)]
    consolidados, agregados, actualizados = sincronizar_data_final(originales, relevantes)
    if nuevas_categorizadas:
        print("[orden] hay nuevas noticias categorizadas; se inicia la ordenación.")
        fecha_actual = datetime.now(serviceIA.TIMEZONE).date()
        try:
            consolidados = ordenar_registros_finales(
                consolidados, fecha_actual, aplicar_orden_ia=True
            )
        except Exception as error:
            print(
                f"No se pudo aplicar el orden; se conservó el orden previo: {error}",
                file=sys.stderr,
            )
    else:
        print("[orden] no hubo noticias nuevas categorizadas; no se reordena.")

    for publicado in consolidados:
        if not isinstance(publicado, dict):
            continue
        identidad = clave_principal_identidad(publicado)
        if identidad is None:
            continue
        for archivado in procesados:
            if isinstance(archivado, dict) and identidad in claves_identidad(archivado):
                archivado["orden"] = publicado.get("orden", 0)
                break

    # Persistir primero el archivo de control permite recuperar data.json si
    # el proceso se interrumpe entre ambos guardados.
    if (
        semilla_agregada
        or nuevos_procesados
        or procesados != procesados_sin_normalizar
    ):
        guardar_json_atomico(PROCESSED_DATA_FILE, procesados)
    if agregados or actualizados or consolidados != originales_sin_normalizar:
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
