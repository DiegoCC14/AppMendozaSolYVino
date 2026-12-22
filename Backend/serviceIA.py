"""Categoriza noticias individualmente y ordena actividades vigentes con IA."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo


MODEL_NAME = "gemini-3.5-flash-lite"
GOOGLE_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL_NAME}:generateContent"
)
MAX_REGISTROS_POR_LLAMADA = 5
ESPERA_REINTENTO_SEGUNDOS = 10
TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")
PROMPT_FILE = Path(__file__).resolve().parent / "Promp Filtro Noticias.txt"
PROMPT_CATEGORIZACION_FILE = (
    Path(__file__).resolve().parent / "Promp Categorizacion Noticias.txt"
)
PROMPT_ORDENAMIENTO_FILE = (
    Path(__file__).resolve().parent / "Promp Ordenamiento Noticias.txt"
)
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"
CAMPOS_CLASIFICACION = (
    "es_actividad",
    "es_garrafa_social",
    "vigente",
    "fecha_actividad",
    "resumen",
)
CAMPO_ORDEN_JUVENIL = "_orden_interes_juvenil"
STATUS_SIN_CATEGORIZAR = "SIN_CATEGORIZAR"
STATUS_CATEGORIZADO = "CATEGORIZADO"
_BLOQUEO_LIMITE_API = threading.Lock()
_SIGUIENTE_LLAMADA_API = 0.0


async def esperar_turno_api():
    """Reserva turnos de 4 segundos para limitar a 15 solicitudes por minuto."""
    global _SIGUIENTE_LLAMADA_API
    with _BLOQUEO_LIMITE_API:
        ahora = time.monotonic()
        inicio = max(ahora, _SIGUIENTE_LLAMADA_API)
        _SIGUIENTE_LLAMADA_API = inicio + 4.0
    espera = inicio - ahora
    if espera > 0:
        await asyncio.sleep(espera)


def obtener_cliente():
    """Obtiene la clave de Google AI Studio desde API_TOKEN."""
    cargar_env_local()
    api_token = os.getenv("API_TOKEN")
    if not api_token:
        raise RuntimeError(
            "Falta configurar API_TOKEN con una clave de Google AI Studio para Gemini API."
        )
    return api_token


class LimitadorLlamadas:
    """Espacia llamadas secuenciales desde que termina cada solicitud."""

    def __init__(self):
        self.ultima_finalizacion = None
        self.lock = asyncio.Lock()

    async def esperar_turno(self, espera_segundos):
        async with self.lock:
            if self.ultima_finalizacion is None:
                return
            ahora = asyncio.get_running_loop().time()
            espera = espera_segundos - (ahora - self.ultima_finalizacion)
            if espera > 0:
                await asyncio.sleep(espera)

    async def registrar_finalizacion(self):
        async with self.lock:
            self.ultima_finalizacion = asyncio.get_running_loop().time()


def cargar_env_local():
    """Carga API_TOKEN desde el .env del proyecto si hace falta."""
    nombre_variable = "API_TOKEN"
    if os.getenv(nombre_variable):
        return

    ruta_env = Path(__file__).resolve().parent / ".env"
    if not ruta_env.is_file():
        return

    try:
        lineas = ruta_env.read_text(encoding="utf-8-sig").splitlines()
    except OSError as error:
        raise RuntimeError("No se pudo leer el archivo .env local.") from error

    for linea in lineas:
        linea = linea.strip()
        if not linea or linea.startswith("#"):
            continue
        if linea.startswith("export "):
            linea = linea[len("export "):].lstrip()

        nombre, separador, valor = linea.partition("=")
        if not separador or nombre.strip() != nombre_variable:
            continue

        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in ("\"", "'"):
            valor = valor[1:-1]
        elif " #" in valor:
            valor = valor.split(" #", 1)[0].rstrip()

        if valor:
            os.environ[nombre_variable] = valor
        return


def cargar_reintentos():
    """Lee la cantidad de reintentos adicionales desde config.json."""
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


def _limpiar_mensaje_error(error):
    """Evita que una excepción llegue a los logs con credenciales incrustadas."""
    mensaje = str(error)
    mensaje = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED]", mensaje)
    mensaje = re.sub(
        r"(?i)(API_TOKEN|api[_ -]?key|token|authorization)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        mensaje,
    )
    return mensaje[:800]


def _espera_reintento(error, intento):
    """Aplica backoff exponencial y respeta Retry-After si Google lo envía."""
    espera = min(ESPERA_REINTENTO_SEGUNDOS * (2 ** (intento - 1)), 120)
    respuesta = getattr(error, "response", None)
    retry_after = getattr(respuesta, "headers", {}).get("Retry-After")
    if not retry_after:
        return espera
    try:
        indicada = float(retry_after)
    except (TypeError, ValueError):
        try:
            fecha_reintento = parsedate_to_datetime(retry_after)
            indicada = (fecha_reintento - datetime.now(fecha_reintento.tzinfo)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return espera
    if indicada > 0:
        return min(indicada, 120)
    return espera


def _referencia_registro(registro):
    """Devuelve identificadores acotados para rastrear un registro en Actions."""
    if not isinstance(registro, dict):
        return "(registro no es objeto JSON)"
    titulo = next(
        (registro.get(campo) for campo in ("titulo", "Título", "Titulo", "title")
         if isinstance(registro.get(campo), str) and registro.get(campo).strip()),
        "(sin título)",
    )
    enlace = registro.get("link")
    if not isinstance(enlace, str) or not enlace.strip():
        enlace = "(sin link)"
    return f"titulo={titulo.strip()[:100]!r}, link={enlace.strip()[:180]}"


def extraer_json(texto):
    """Parsea una respuesta JSON, aunque venga dentro de Markdown."""
    texto = texto.strip()
    if texto.startswith("```"):
        texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto, flags=re.IGNORECASE)

    inicio = texto.find("[")
    fin = texto.rfind("]")
    if inicio < 0 or fin < inicio:
        raise ValueError("El modelo no devolvió una lista JSON.")
    resultado = json.loads(texto[inicio:fin + 1])
    if not isinstance(resultado, list):
        raise ValueError("La respuesta del modelo debe ser una lista JSON.")
    return resultado


def extraer_objeto_json(texto):
    """Extrae un objeto JSON de la respuesta del modelo, incluso con prefijos."""
    inicio = texto.find("{")
    if inicio < 0:
        raise ValueError("El modelo no devolvió un objeto JSON.")
    try:
        resultado, _ = json.JSONDecoder().raw_decode(texto[inicio:])
    except json.JSONDecodeError as error:
        raise ValueError("El modelo devolvió un objeto JSON inválido.") from error
    if not isinstance(resultado, dict):
        raise ValueError("La respuesta del modelo debe ser un objeto JSON.")
    return resultado


def validar_clasificacion(resultado, exigir_orden_juvenil=False):
    """Valida los campos de clasificación devueltos para una noticia."""
    if not isinstance(resultado, dict):
        raise ValueError("Cada resultado de IA debe ser un objeto JSON.")

    faltantes = [campo for campo in CAMPOS_CLASIFICACION if campo not in resultado]
    if exigir_orden_juvenil and "interes_juvenil" not in resultado:
        faltantes.append("interes_juvenil")
    if faltantes:
        raise ValueError("Faltan atributos de IA: " + ", ".join(faltantes))

    interes_juvenil = resultado.get("interes_juvenil")
    if exigir_orden_juvenil and (
        type(interes_juvenil) is not int or interes_juvenil < 1 or interes_juvenil > 5
    ):
        raise ValueError("'interes_juvenil' debe ser un entero entre 1 y 5.")

    actividad = resultado.get("es_actividad")
    garrafa_social = resultado.get("es_garrafa_social")
    vigente = resultado.get("vigente")
    if type(actividad) is not bool:
        raise ValueError("La respuesta debe incluir 'es_actividad' booleano.")
    if type(garrafa_social) is not bool:
        raise ValueError("La respuesta debe incluir 'es_garrafa_social' booleano.")
    if vigente is not True and vigente is not False and vigente is not None:
        raise ValueError("'vigente' debe ser true, false o null.")
    if actividad and garrafa_social:
        raise ValueError("Una noticia no puede ser actividad y Garrafa Social a la vez.")

    fecha = resultado.get("fecha_actividad")
    resumen = resultado.get("resumen")
    if fecha is not None and not isinstance(fecha, str):
        raise ValueError("'fecha_actividad' debe ser texto o null.")
    if resumen is not None and not isinstance(resumen, str):
        raise ValueError("'resumen' debe ser texto o null.")
    if actividad and vigente is False:
        actividad = False

    clasificacion = {
        "es_actividad": actividad,
        "es_garrafa_social": garrafa_social,
        "vigente": vigente,
        "fecha_actividad": fecha,
        "resumen": resumen,
    }
    if exigir_orden_juvenil:
        clasificacion[CAMPO_ORDEN_JUVENIL] = interes_juvenil
    return clasificacion


def tiene_atributos_ia(registro):
    """Comprueba si un registro ya tiene una clasificación IA válida."""
    if not isinstance(registro, dict):
        return False
    try:
        validar_clasificacion(registro)
    except (TypeError, ValueError):
        return False
    return True


def es_relevante(registro):
    """Indica si la clasificación habilita su presencia en data.json."""
    if not isinstance(registro, dict):
        return False
    return (
        registro.get("es_actividad") is True
        or registro.get("es_garrafa_social") is True
    )


def construir_prompt(registros):
    plantilla = PROMPT_FILE.read_text(encoding="utf-8")
    if "{{NOTICIAS_JSON}}" not in plantilla:
        raise ValueError(f"{PROMPT_FILE.name} no contiene el marcador {{NOTICIAS_JSON}}.")

    fecha_actual = datetime.now(TIMEZONE).date().isoformat()
    noticias_json = json.dumps(registros, ensure_ascii=False)
    prompt = plantilla.replace("{{NOTICIAS_JSON}}", noticias_json)
    return f"FECHA ACTUAL: {fecha_actual}\n\n{prompt}"


def construir_prompt_categoria(registro):
    """Construye la solicitud individual usando el prompt tipado del proyecto."""
    fecha_actual = datetime.now(TIMEZONE).date().isoformat()
    try:
        plantilla = PROMPT_CATEGORIZACION_FILE.read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(
            f"No se pudo leer {PROMPT_CATEGORIZACION_FILE.name}."
        ) from error
    if "{{NOTICIA_JSON}}" not in plantilla or "{{FECHA_ACTUAL}}" not in plantilla:
        raise ValueError(
            f"{PROMPT_CATEGORIZACION_FILE.name} no contiene los marcadores requeridos."
        )
    return plantilla.replace("{{FECHA_ACTUAL}}", fecha_actual).replace(
        "{{NOTICIA_JSON}}", json.dumps(registro, ensure_ascii=False)
    )


def validar_categoria_noticia(resultado, titulo_esperado=None):
    """Valida los campos y tipos de una categorizaci?n individual."""
    if not isinstance(resultado, dict):
        raise ValueError("La categorizaci?n debe ser un objeto JSON.")
    if not isinstance(titulo_esperado, str) or not titulo_esperado.strip():
        raise ValueError("La noticia original debe tener un título String no vacío.")

    actividad = resultado.get("es_actividad")
    garrafa_social = resultado.get("es_garrafa_social")
    vigente = resultado.get("vigente")
    if type(actividad) is not bool:
        raise ValueError("'es_actividad' debe ser booleano.")
    if type(garrafa_social) is not bool:
        raise ValueError("'es_garrafa_social' debe ser booleano.")
    if actividad and garrafa_social:
        raise ValueError("Actividad y Garrafa Social son mutuamente excluyentes.")
    if vigente is not True and vigente is not False and vigente is not None:
        raise ValueError("'vigente' debe ser true, false o null.")
    actividad_camel = resultado.get("esActividad")
    if type(actividad_camel) is not bool or actividad_camel is not actividad:
        raise ValueError("'esActividad' debe coincidir con 'es_actividad'.")

    if resultado.get("status") != STATUS_CATEGORIZADO:
        raise ValueError("'status' debe ser CATEGORIZADO para aceptar la respuesta.")
    orden = resultado.get("orden")
    if type(orden) is not int or orden < 0:
        raise ValueError("'orden' debe ser un entero no negativo.")

    caducidad = resultado.get("fechaCaducidadActividad")
    if caducidad is not None:
        if not isinstance(caducidad, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", caducidad):
            raise ValueError("'fechaCaducidadActividad' debe ser DATE ISO o null.")
        datetime.strptime(caducidad, "%Y-%m-%d")

    fechas = resultado.get("fechasActividad")
    if not isinstance(fechas, list):
        raise ValueError("'fechasActividad' debe ser una lista de DATE ISO.")
    for fecha in fechas:
        if not isinstance(fecha, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha):
            raise ValueError("Cada fecha de 'fechasActividad' debe ser DATE ISO.")
        datetime.strptime(fecha, "%Y-%m-%d")

    fecha_actividad = resultado.get("fecha_actividad")
    if fecha_actividad is not None and not isinstance(fecha_actividad, str):
        raise ValueError("'fecha_actividad' debe ser String o null.")
    if fecha_actividad is not None:
        fechas_fecha_actividad = re.findall(r"\d{4}-\d{2}-\d{2}", fecha_actividad)
        if not fechas_fecha_actividad or re.sub(
            r"\d{4}-\d{2}-\d{2}", "", fecha_actividad
        ).strip(" /-"):
            raise ValueError("'fecha_actividad' debe contener fechas ISO.")
        for fecha in fechas_fecha_actividad:
            datetime.strptime(fecha, "%Y-%m-%d")
    resumen = resultado.get("resumen")
    if not isinstance(resumen, str):
        raise ValueError("'resumen' debe ser String.")
    palabras_resumen = resumen.split()
    if len(palabras_resumen) > 30:
        resumen = " ".join(palabras_resumen[:29]) + "…"
    if caducidad is None and fechas:
        caducidad = max(fechas)
    return {
        # El título viene de la fuente; la IA no lo reescribe.
        "titulo": titulo_esperado,
        "es_actividad": actividad,
        "es_garrafa_social": garrafa_social,
        "vigente": vigente,
        "fecha_actividad": fecha_actividad,
        "esActividad": actividad,
        "fechaCaducidadActividad": caducidad,
        "fechasActividad": list(dict.fromkeys(fechas)),
        "resumen": resumen,
        "status": STATUS_CATEGORIZADO,
        "orden": orden,
    }


async def categorizar_noticia_async(registro):
    """Clasifica una sola noticia por solicitud y devuelve sus campos añadidos."""
    cliente = obtener_cliente()
    reintentos = cargar_reintentos()
    total_intentos = reintentos + 1
    error_final = None
    for intento in range(1, total_intentos + 1):
        try:
            await esperar_turno_api()
            respuesta = await asyncio.to_thread(
                _solicitar_completions,
                cliente,
                construir_prompt_categoria(registro),
                True,
            )
            resultado = extraer_objeto_json(respuesta)
            titulo = registro.get("titulo") if isinstance(registro, dict) else None
            return validar_categoria_noticia(resultado, titulo_esperado=titulo)
        except Exception as error:
            error_final = error
            print(
                f"[IA][categoria] intento {intento}/{total_intentos}: "
                f"{_limpiar_mensaje_error(error)}",
                file=sys.stderr,
            )
            if intento < total_intentos:
                espera = _espera_reintento(error, intento)
                print(
                    f"[IA][categoria] próximo intento en {espera:.0f}s.",
                    file=sys.stderr,
                )
                await asyncio.sleep(espera)
    raise RuntimeError(
        "No se pudo categorizar la noticia: "
        f"{_limpiar_mensaje_error(error_final or 'error desconocido')}"
    )


def categorizar_noticia(registro):
    """Interfaz síncrona para categorizar exactamente un registro."""
    return asyncio.run(categorizar_noticia_async(registro))


async def ordenar_noticias_async(noticias):
    """Ordena cronol?gicamente y desempata con la puntuaci?n de atractivo."""
    if not noticias:
        return []
    intereses = await interes_noticias_async(noticias)
    fechas = []
    for noticia in noticias:
        valor = noticia.get("fechaProximaActividad")
        try:
            fechas.append(datetime.strptime(valor, "%Y-%m-%d").date())
        except (TypeError, ValueError):
            fechas.append(datetime.max.date())
    posiciones = sorted(
        range(len(noticias)),
        key=lambda indice: (fechas[indice], -intereses[indice], indice),
    )
    ordenes = [0] * len(noticias)
    for orden, indice in enumerate(posiciones, start=1):
        ordenes[indice] = orden
    return ordenes


def ordenar_noticias(noticias):
    """Interfaz s?ncrona compatible con el orden cronol?gico + atractivo."""
    return asyncio.run(ordenar_noticias_async(noticias))


def construir_prompt_interes(noticias):
    """Carga el prompt de puntuación y prepara solo título, resumen y fecha."""
    plantilla = PROMPT_ORDENAMIENTO_FILE.read_text(encoding="utf-8")
    if "{{NOTICIAS_JSON}}" not in plantilla:
        raise ValueError(
            f"{PROMPT_ORDENAMIENTO_FILE.name} no contiene el marcador requerido."
        )
    payload = [
        {
            "titulo": noticia.get("titulo", ""),
            "resumen": noticia.get("resumen", ""),
            "fechaProximaActividad": noticia.get("fechaProximaActividad", ""),
        }
        for noticia in noticias
    ]
    return plantilla.replace(
        "{{NOTICIAS_JSON}}", json.dumps(payload, ensure_ascii=False)
    )


async def interes_noticias_async(noticias):
    """Puntúa el atractivo para jóvenes/familias; no ordena por fecha."""
    if not noticias:
        return []
    cliente = obtener_cliente()
    reintentos = cargar_reintentos()
    ultimo_error = None
    prompt = construir_prompt_interes(noticias)
    for intento in range(1, reintentos + 2):
        try:
            await esperar_turno_api()
            texto = await asyncio.to_thread(
                _solicitar_completions, cliente, prompt, True
            )
            respuesta = extraer_objeto_json(texto)
            puntuaciones = respuesta.get("puntuaciones")
            if not isinstance(puntuaciones, list) or len(puntuaciones) != len(noticias):
                raise ValueError("La IA devolvió una cantidad incorrecta de puntuaciones.")
            valores = [
                elemento.get("interes") if isinstance(elemento, dict) else None
                for elemento in puntuaciones
            ]
            if any(type(valor) is not int or not 1 <= valor <= 100 for valor in valores):
                raise ValueError("Cada puntuación de atractivo debe ser un entero entre 1 y 100.")
            return valores
        except Exception as error:
            ultimo_error = error
            print(
                f"[IA][interes] intento {intento}/{reintentos + 1}: "
                f"{_limpiar_mensaje_error(error)}",
                file=sys.stderr,
            )
            if intento < reintentos + 1:
                espera = _espera_reintento(error, intento)
                print(f"[IA][interes] próximo intento en {espera:.0f}s.", file=sys.stderr)
                await asyncio.sleep(espera)
    raise RuntimeError(
        "No se pudieron puntuar las noticias: "
        f"{_limpiar_mensaje_error(ultimo_error or 'error desconocido')}"
    )


def interes_noticias(noticias):
    """Interfaz síncrona de una sola llamada lógica para puntuar atractivos."""
    return asyncio.run(interes_noticias_async(noticias))


def _solicitar_completions(api_token, prompt, json_output=False):
    """Invoca Google Gemini API con Gemini Flash-Lite y devuelve el texto."""
    try:
        import requests
    except ImportError as error:
        raise RuntimeError("Falta instalar la dependencia requests.") from error

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "maxOutputTokens": 16384,
            "temperature": 0.3,
            "topP": 0.95,
        },
    }
    if json_output:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    respuesta = requests.post(
        GOOGLE_API_URL,
        headers={
            "x-goog-api-key": api_token,
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=120,
    )
    respuesta.raise_for_status()
    respuesta_json = respuesta.json()
    candidatos = respuesta_json.get("candidates")
    if not isinstance(candidatos, list) or not candidatos:
        raise ValueError("Google devolvió una respuesta sin candidatos.")
    candidato = candidatos[0]
    razon_fin = candidato.get("finishReason")
    if razon_fin == "MAX_TOKENS":
        raise ValueError("Google terminó la respuesta por límite de tokens.")
    partes = candidato.get("content", {}).get("parts", [])
    contenido = "".join(
        parte.get("text", "") for parte in partes
        if isinstance(parte, dict) and isinstance(parte.get("text"), str)
    )
    if not contenido.strip():
        raise ValueError("Google devolvió contenido vacío o con formato inesperado.")
    return contenido


async def _solicitar_lote_con_reintentos(
    registros,
    cliente,
    reintentos,
    numero_lote,
    limitador,
):
    total_intentos = reintentos + 1
    for intento in range(1, total_intentos + 1):
        respuesta_texto = ""
        try:
            if intento > 1:
                await limitador.esperar_turno(ESPERA_REINTENTO_SEGUNDOS)
            try:
                respuesta_texto = await asyncio.to_thread(
                    _solicitar_completions,
                    cliente,
                    construir_prompt(registros),
                    True,
                )
            finally:
                await limitador.registrar_finalizacion()
            if not respuesta_texto.strip():
                raise ValueError("El modelo devolvio una respuesta vacia.")
            return extraer_json(respuesta_texto)
        except Exception as error:
            print(
                f"[IA][lote {numero_lote}] fallo en intento "
                f"{intento}/{total_intentos} ({type(error).__name__}): "
                f"{_limpiar_mensaje_error(error)}",
                file=sys.stderr,
            )
            if respuesta_texto:
                fragmento = _limpiar_mensaje_error(
                    re.sub(r"\s+", " ", respuesta_texto).strip()[:400]
                )
                print(
                    f"[IA][lote {numero_lote}] respuesta recibida "
                    f"({len(respuesta_texto)} caracteres); inicio={fragmento!r}",
                    file=sys.stderr,
                )
            if intento < total_intentos:
                print(
                    f"[IA][lote {numero_lote}] reintento en "
                    f"{ESPERA_REINTENTO_SEGUNDOS} segundos.",
                    file=sys.stderr,
                )
    print(
        f"[IA][lote {numero_lote}] se agotaron {total_intentos} intento(s); "
        f"{len(registros)} registro(s) quedan sin clasificar.",
        file=sys.stderr,
    )
    return None


async def _probar_ia_con_reintentos(cliente, reintentos, limitador):
    total_intentos = reintentos + 1
    print("[IA][preflight] comprobando respuesta 'IA activo'...", file=sys.stderr)

    for intento in range(1, total_intentos + 1):
        respuesta_texto = ""
        try:
            if intento > 1:
                await limitador.esperar_turno(ESPERA_REINTENTO_SEGUNDOS)
            try:
                respuesta_texto = await asyncio.to_thread(
                    _solicitar_completions,
                    cliente,
                    'Responde exactamente con el texto: IA activo',
                )
            finally:
                await limitador.registrar_finalizacion()
            respuesta_texto = respuesta_texto.strip()
            if respuesta_texto != "IA activo":
                fragmento = _limpiar_mensaje_error(respuesta_texto[:200])
                raise ValueError(f"respuesta inesperada del modelo: {fragmento!r}")
            print("[IA][preflight] IA activo; comienza la clasificacion.", file=sys.stderr)
            return True
        except Exception as error:
            print(
                f"[IA][preflight] fallo en intento {intento}/{total_intentos} "
                f"({type(error).__name__}): {_limpiar_mensaje_error(error)}",
                file=sys.stderr,
            )
            if intento < total_intentos:
                print(
                    f"[IA][preflight] reintento en {ESPERA_REINTENTO_SEGUNDOS} segundos.",
                    file=sys.stderr,
                )

    print(
        "[IA][preflight] ERROR: no se pudo confirmar 'IA activo'; "
        "se omite la clasificacion. Revisar credenciales, acceso al modelo y API.",
        file=sys.stderr,
    )
    return False


def _clave_link(registro):
    enlace = registro.get("link") if isinstance(registro, dict) else None
    if isinstance(enlace, str) and enlace.strip():
        return enlace.strip().rstrip("/").casefold()
    return None


async def clasificar_lote(
    registros,
    cliente,
    reintentos,
    numero_lote,
    limitador,
):
    """Clasifica hasta diez noticias; descarta respuestas incompletas."""
    if len(registros) > MAX_REGISTROS_POR_LLAMADA:
        raise ValueError(
            f"Un lote no puede superar {MAX_REGISTROS_POR_LLAMADA} registros."
        )
    if type(reintentos) is not int or reintentos < 0:
        raise ValueError("'reintentos' debe ser un entero no negativo.")

    resultados = await _solicitar_lote_con_reintentos(
        registros,
        cliente,
        reintentos,
        numero_lote,
        limitador,
    )
    if resultados is None:
        return []

    print(
        f"[IA][lote {numero_lote}] enviados={len(registros)}, "
        f"respuestas_recibidas={len(resultados)}",
        file=sys.stderr,
    )
    if len(resultados) != len(registros):
        print(
            f"[IA][lote {numero_lote}] cantidad distinta: faltan "
            f"{max(0, len(registros) - len(resultados))}, sobran "
            f"{max(0, len(resultados) - len(registros))} respuesta(s).",
            file=sys.stderr,
        )

    # Si la IA omite noticias incompletas, el enlace permite asociar las
    # respuestas restantes con su registro original sin desplazar posiciones.
    por_link = {}
    for indice, registro in enumerate(registros):
        enlace = _clave_link(registro)
        if enlace:
            por_link.setdefault(enlace, []).append(indice)

    if len(resultados) == len(registros) and all(
        _clave_link(resultado) is None for resultado in resultados
    ):
        respuestas_por_indice = list(enumerate(resultados))
    else:
        respuestas_por_indice = []
        indices_usados = set()
        for posicion, resultado in enumerate(resultados):
            enlace = _clave_link(resultado)
            indices = por_link.get(enlace, [])
            if indices:
                indice = indices.pop(0)
            elif enlace is None and len(resultados) == len(registros) and posicion not in indices_usados:
                indice = posicion
            else:
                print(
                    f"[IA][lote {numero_lote}] se descarta respuesta "
                    f"#{posicion + 1}: link ausente o no coincide con las noticias "
                    "enviadas; no se puede asociar con seguridad.",
                    file=sys.stderr,
                )
                continue
            indices_usados.add(indice)
            respuestas_por_indice.append((indice, resultado))
        respuestas_por_indice.sort(key=lambda elemento: elemento[0])

    clasificados = []
    for indice, resultado in respuestas_por_indice:
        try:
            clasificacion = validar_clasificacion(resultado, exigir_orden_juvenil=True)
        except (TypeError, ValueError) as error:
            print(
                f"[IA][lote {numero_lote}] noticia #{indice + 1} descartada; "
                f"{_referencia_registro(registros[indice])}; "
                f"respuesta invalida ({type(error).__name__}): "
                f"{_limpiar_mensaje_error(error)}",
                file=sys.stderr,
            )
            continue
        clasificados.append({**registros[indice], **clasificacion})

    print(
        f"[IA][lote {numero_lote}] clasificados={len(clasificados)}, "
        f"descartados={len(registros) - len(clasificados)}",
        file=sys.stderr,
    )
    return clasificados


async def clasificar_registros_async(registros):
    """Clasifica lotes secuencialmente y espera a que terminen todos."""
    registros_validos = [registro for registro in registros if isinstance(registro, dict)]
    invalidos = len(registros) - len(registros_validos)
    if invalidos:
        print(f"Se omiten {invalidos} registros que no son objetos JSON.", file=sys.stderr)
    if not registros_validos:
        return [], invalidos

    try:
        reintentos = cargar_reintentos()
    except (RuntimeError, ValueError) as error:
        print(f"No se pudo cargar la configuraci?n de reintentos: {error}", file=sys.stderr)
        return [], invalidos + len(registros_validos)

    try:
        cliente = obtener_cliente()
    except (RuntimeError, OSError) as error:
        print(f"No se pudo iniciar la clasificaci?n con IA: {error}", file=sys.stderr)
        return [], invalidos + len(registros_validos)

    total_lotes = (
        len(registros_validos) + MAX_REGISTROS_POR_LLAMADA - 1
    ) // MAX_REGISTROS_POR_LLAMADA
    limitador = LimitadorLlamadas()
    lotes = [
        registros_validos[inicio:inicio + MAX_REGISTROS_POR_LLAMADA]
        for inicio in range(0, len(registros_validos), MAX_REGISTROS_POR_LLAMADA)
    ]

    if not await _probar_ia_con_reintentos(
        cliente,
        reintentos,
        limitador,
    ):
        return [], invalidos + len(registros_validos)

    resultados_lotes = []
    for numero_lote, lote in enumerate(lotes, start=1):
        print(
            f"Clasificando lote {numero_lote}/{total_lotes} "
            f"({len(lote)} registros)...",
            file=sys.stderr,
        )
        try:
            resultados_lote = await clasificar_lote(
                lote,
                cliente,
                reintentos=reintentos,
                numero_lote=numero_lote,
                limitador=limitador,
            )
        except Exception as error:
            resultados_lote = error
        resultados_lotes.append(resultados_lote)

    clasificados = []
    errores = invalidos
    for numero_lote, (lote, resultados_lote) in enumerate(
        zip(lotes, resultados_lotes),
        start=1,
    ):
        if isinstance(resultados_lote, Exception):
            print(
                f"[IA][lote {numero_lote}] error inesperado "
                f"({type(resultados_lote).__name__}): "
                f"{_limpiar_mensaje_error(resultados_lote)}",
                file=sys.stderr,
            )
            errores += len(lote)
            continue
        clasificados.extend(resultados_lote)
        errores += len(lote) - len(resultados_lote)

    # El orden se calcula sobre todos los lotes; el dato auxiliar no se guarda.
    clasificados.sort(
        key=lambda registro: registro.get(CAMPO_ORDEN_JUVENIL, 1),
        reverse=True,
    )
    for registro in clasificados:
        registro.pop(CAMPO_ORDEN_JUVENIL, None)
    print(
        f"[IA] resumen total: entrada={len(registros)}, "
        f"clasificados={len(clasificados)}, errores={errores}",
        file=sys.stderr,
    )
    return clasificados, errores


def clasificar_registros(registros):
    """Interfaz s?ncrona para el orquestador; espera a todos los lotes async."""
    return asyncio.run(clasificar_registros_async(registros))

def filtrar_nuevos_registros(registros):
    """Conserva actividades y avisos de Garrafa Social clasificados."""
    clasificados, errores = clasificar_registros(registros)
    relevantes = [registro for registro in clasificados if es_relevante(registro)]
    return relevantes, errores


def cargar_registros_prueba(ruta):
    """Carga una lista de noticias para probar una única llamada al servicio."""
    with Path(ruta).open("r", encoding="utf-8") as archivo:
        contenido = json.load(archivo)

    if isinstance(contenido, list):
        registros = contenido
    elif isinstance(contenido, dict):
        registros = next(
            (
                contenido[clave]
                for clave in ("noticias", "data", "items", "results")
                if isinstance(contenido.get(clave), list)
            ),
            [contenido],
        )
    else:
        raise ValueError("El JSON de prueba debe contener un objeto o una lista.")

    registros = [registro for registro in registros if isinstance(registro, dict)]
    if not registros:
        raise ValueError("El JSON no contiene noticias en formato de objeto.")
    return registros[:MAX_REGISTROS_POR_LLAMADA]


def main():
    """Prueba una llamada a IA con un registro de ejemplo o un JSON local."""
    if len(sys.argv) > 2:
        print("Uso: python serviceIA.py [ruta_json]", file=sys.stderr)
        return 2

    if len(sys.argv) == 2:
        try:
            registros = cargar_registros_prueba(sys.argv[1])
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"No se pudo cargar el JSON de prueba: {error}", file=sys.stderr)
            return 2
    else:
        registros = [{
            "titulo": "Prueba de conexión con el servicio de IA",
            "link": "https://example.invalid/prueba-servicio-ia",
            "contenido": (
                "Registro sintético para verificar la conexión. "
                "No anuncia una actividad ni información de Garrafa Social."
            ),
        }]

    try:
        print(f"Enviando una llamada de prueba con {len(registros)} registro(s)...")
        resultados, errores = clasificar_registros(registros)
    except Exception as error:
        print(f"Falló la prueba del servicio de IA: {error}", file=sys.stderr)
        return 1

    print(json.dumps(resultados, ensure_ascii=False, indent=2))
    if errores:
        print(f"Noticias omitidas por respuesta incompleta/error: {errores}", file=sys.stderr)
        return 1
    print("Prueba de conexión completada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
