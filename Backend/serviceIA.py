"""Clasifica noticias con IA en lotes de hasta diez registros."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


MODEL_NAME = "gemma-4-26b-a4b-it"
MAX_REGISTROS_POR_LLAMADA = 10
MAX_LLAMADAS_CONCURRENTES = 5
MAX_LLAMADAS_POR_MINUTO = 30
TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")
PROMPT_FILE = Path(__file__).resolve().parent / "Promp Filtro Noticias.txt"
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"
CAMPOS_CLASIFICACION = (
    "es_actividad",
    "es_garrafa_social",
    "vigente",
    "fecha_actividad",
    "resumen",
)


def obtener_cliente():
    """Crea el cliente de IA usando una variable de entorno."""
    cargar_env_local()
    api_key = os.getenv("IASTUDIO_API_CLAVE")
    if not api_key:
        raise RuntimeError("Falta configurar la variable de entorno IASTUDIO_API_CLAVE.")

    try:
        from google import genai
    except ImportError as error:
        raise RuntimeError("Falta instalar la dependencia google-genai.") from error
    return genai.Client(api_key=api_key).aio


class LimitadorLlamadas:
    """Aplica un límite deslizante de llamadas por minuto."""

    def __init__(self, limite, ventana_segundos):
        self.limite = limite
        self.ventana_segundos = ventana_segundos
        self.marcas_tiempo = deque()
        self.lock = asyncio.Lock()

    async def esperar_turno(self):
        while True:
            async with self.lock:
                ahora = asyncio.get_running_loop().time()
                while (
                    self.marcas_tiempo
                    and ahora - self.marcas_tiempo[0] >= self.ventana_segundos
                ):
                    self.marcas_tiempo.popleft()

                if len(self.marcas_tiempo) < self.limite:
                    self.marcas_tiempo.append(ahora)
                    return

                espera = self.ventana_segundos - (ahora - self.marcas_tiempo[0])
            await asyncio.sleep(max(espera, 0))


def cargar_env_local():
    """Carga IASTUDIO_API_CLAVE desde el .env del proyecto si hace falta."""
    nombre_variable = "IASTUDIO_API_CLAVE"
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


def validar_clasificacion(resultado):
    """Valida los campos de clasificación devueltos para una noticia."""
    if not isinstance(resultado, dict):
        raise ValueError("Cada resultado de IA debe ser un objeto JSON.")

    faltantes = [campo for campo in CAMPOS_CLASIFICACION if campo not in resultado]
    if faltantes:
        raise ValueError("Faltan atributos de IA: " + ", ".join(faltantes))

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

    return {
        "es_actividad": actividad,
        "es_garrafa_social": garrafa_social,
        "vigente": vigente,
        "fecha_actividad": fecha,
        "resumen": resumen,
    }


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


async def _solicitar_lote_con_reintentos(
    registros,
    cliente,
    reintentos,
    numero_lote,
    semaforo,
    limitador,
):
    total_intentos = reintentos + 1
    for intento in range(1, total_intentos + 1):
        try:
            async with semaforo:
                await limitador.esperar_turno()
                respuesta = await cliente.models.generate_content(
                    model=MODEL_NAME,
                    contents=construir_prompt(registros),
                )
            if not respuesta.text or not respuesta.text.strip():
                raise ValueError("El modelo devolvió una respuesta vacía.")
            return extraer_json(respuesta.text)
        except Exception as error:
            print(
                f"Error en la llamada del lote {numero_lote}, intento "
                f"{intento}/{total_intentos}: {error}",
                file=sys.stderr,
            )
            if intento < total_intentos:
                await asyncio.sleep(min(2 ** (intento - 1), 30))
    return None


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
    semaforo,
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
        semaforo,
        limitador,
    )
    if resultados is None:
        return []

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
                    "Se descarta una respuesta sin link de origen reconocible.",
                    file=sys.stderr,
                )
                continue
            indices_usados.add(indice)
            respuestas_por_indice.append((indice, resultado))
        respuestas_por_indice.sort(key=lambda elemento: elemento[0])

    clasificados = []
    for indice, resultado in respuestas_por_indice:
        try:
            clasificacion = validar_clasificacion(resultado)
        except (TypeError, ValueError) as error:
            print(
                f"Se descarta la noticia {indice + 1} del lote {numero_lote}: "
                f"la respuesta de IA está incompleta o no es válida ({error}).",
                file=sys.stderr,
            )
            continue
        clasificados.append({**registros[indice], **clasificacion})

    return clasificados


async def clasificar_registros_async(registros):
    """Clasifica lotes concurrentemente y espera a que terminen todos."""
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
    semaforo = asyncio.Semaphore(MAX_LLAMADAS_CONCURRENTES)
    limitador = LimitadorLlamadas(MAX_LLAMADAS_POR_MINUTO, 60)
    lotes = [
        registros_validos[inicio:inicio + MAX_REGISTROS_POR_LLAMADA]
        for inicio in range(0, len(registros_validos), MAX_REGISTROS_POR_LLAMADA)
    ]

    async with cliente as cliente_async:
        tareas = []
        for numero_lote, lote in enumerate(lotes, start=1):
            print(
                f"Clasificando lote {numero_lote}/{total_lotes} "
                f"({len(lote)} registros)...",
                file=sys.stderr,
            )
            tareas.append(asyncio.create_task(
                clasificar_lote(
                    lote,
                    cliente_async,
                    reintentos=reintentos,
                    numero_lote=numero_lote,
                    semaforo=semaforo,
                    limitador=limitador,
                )
            ))

        # gather conserva el orden y espera a que finalicen todos los lotes.
        resultados_lotes = await asyncio.gather(*tareas, return_exceptions=True)

    clasificados = []
    errores = invalidos
    for numero_lote, (lote, resultados_lote) in enumerate(
        zip(lotes, resultados_lotes),
        start=1,
    ):
        if isinstance(resultados_lote, Exception):
            print(f"Fall? el lote {numero_lote}: {resultados_lote}", file=sys.stderr)
            errores += len(lote)
            continue
        clasificados.extend(resultados_lote)
        errores += len(lote) - len(resultados_lote)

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
