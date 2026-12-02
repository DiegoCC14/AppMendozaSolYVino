import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent.parent
URL_ARCHIVO = "https://www.diariomendoza.com.ar/entretenimiento/"
DOMINIO = "www.diariomendoza.com.ar"
LIMITE = 10
ARCHIVO_SALIDA = BASE_DIR / "Actividades/diario-mendoza.json"
PAUSA = 0.5
TIMEOUT = 30

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-AR,es;q=0.9,en;q=0.8",
}

session = requests.Session()
session.headers.update(HEADERS)


def obtener_soup(url):
    """Descarga una página y devuelve su HTML parseado."""
    response = session.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return BeautifulSoup(response.text, "html.parser")


def extraer_imagen(img, pagina_url):
    """Obtiene la imagen de una tarjeta o artículo."""
    if img is None:
        return None

    srcset = img.get("srcset")
    if srcset:
        opciones = []
        for opcion in srcset.split(","):
            partes = opcion.strip().split()
            if not partes:
                continue
            ancho = 0
            if len(partes) > 1:
                coincidencia = re.search(r"(\d+)w", partes[1])
                if coincidencia:
                    ancho = int(coincidencia.group(1))
            opciones.append((ancho, partes[0]))
        if opciones:
            return urljoin(pagina_url, max(opciones)[1])

    for atributo in ("data-src", "data-lazy-src", "src"):
        valor = img.get(atributo)
        if valor and not valor.startswith("data:image"):
            return urljoin(pagina_url, valor)
    return None


def extraer_tarjetas(soup):
    """Extrae título, enlace, imagen y bajada de las noticias."""
    noticias = []
    vistos = set()

    for tarjeta in soup.select("#content-news article.noti-box"):
        enlace = tarjeta.select_one(".info h2.tit a[href]")
        if not enlace:
            enlace = tarjeta.select_one("h2.tit a[href]")
        if not enlace:
            continue

        titulo = enlace.get_text(" ", strip=True)
        link = urljoin(URL_ARCHIVO, enlace["href"]).split("#")[0]
        parsed = urlparse(link)
        if (
            not titulo
            or parsed.scheme not in ("http", "https")
            or parsed.netloc != DOMINIO
            or link in vistos
        ):
            continue

        vistos.add(link)
        imagen = extraer_imagen(tarjeta.select_one("img.cst_img"), URL_ARCHIVO)
        bajada = tarjeta.select_one("p.text")
        noticias.append({
            "titulo": titulo,
            "link": link,
            "imagen": imagen,
            "contenido": bajada.get_text(" ", strip=True) if bajada else None,
            "fecha_publicacion": None,
            "fecha_creacion": datetime.now().strftime("%Y-%m-%d"),
        })

    return noticias


def obtener_datos_schema(soup):
    """Busca los datos NewsArticle embebidos en JSON-LD."""
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            datos = json.loads(script.string or script.get_text())
        except (json.JSONDecodeError, TypeError):
            continue

        elementos = datos if isinstance(datos, list) else [datos]
        for elemento in elementos:
            if isinstance(elemento, dict) and elemento.get("@type") == "NewsArticle":
                return elemento
    return {}


def extraer_contenido(noticia):
    """Completa el artículo con su texto, imagen y fecha."""
    try:
        soup = obtener_soup(noticia["link"])
    except requests.RequestException as error:
        print(f"  Error al descargar la nota: {error}")
        return

    meta_imagen = soup.select_one('meta[property="og:image"]')
    if meta_imagen and meta_imagen.get("content"):
        noticia["imagen"] = urljoin(noticia["link"], meta_imagen["content"])
    else:
        noticia["imagen"] = extraer_imagen(
            soup.select_one("figure.image-detail img"), noticia["link"]
        ) or noticia["imagen"]

    articulo = soup.select_one("article.content")
    if articulo:
        # Quitar notas relacionadas, multimedia incrustada y scripts.
        for elemento in articulo.select(
            ".rela, script, style, iframe, .raw-html-embed, "
            ".fb-post, .twitter-tweet"
        ):
            elemento.decompose()

        parrafos = [
            re.sub(r"\s+", " ", parrafo.get_text(" ", strip=True))
            for parrafo in articulo.select("p")
        ]
        bloques = [texto for texto in parrafos if texto]
        if bloques:
            noticia["contenido"] = "\n\n".join(bloques)
        else:
            texto = articulo.get_text("\n", strip=True)
            if texto:
                noticia["contenido"] = texto

    datos = obtener_datos_schema(soup)
    fecha = datos.get("datePublished") or datos.get("dateCreated")
    if fecha:
        noticia["fecha_publicacion"] = fecha


def guardar_json(noticias):
    """Guarda el avance en JSON UTF-8."""
    ARCHIVO_SALIDA.parent.mkdir(parents=True, exist_ok=True)
    with ARCHIVO_SALIDA.open("w", encoding="utf-8") as archivo:
        json.dump(noticias, archivo, ensure_ascii=False, indent=2)


def obtener_noticias():
    """Recorre la paginación ?p=N hasta alcanzar el límite."""
    noticias = []
    vistos = set()
    pagina = 1

    while len(noticias) < LIMITE:
        url = URL_ARCHIVO if pagina == 1 else f"{URL_ARCHIVO}?p={pagina}"
        print(f"Consultando página {pagina}: {url}")

        try:
            soup = obtener_soup(url)
        except requests.RequestException as error:
            print(f"Error al descargar la página: {error}")
            break

        tarjetas = extraer_tarjetas(soup)
        nuevas = [noticia for noticia in tarjetas if noticia["link"] not in vistos]
        if not nuevas:
            print("No se encontraron más noticias.")
            break

        for noticia in nuevas:
            if len(noticias) >= LIMITE:
                break
            vistos.add(noticia["link"])
            noticias.append(noticia)

        print(f"Noticias recopiladas: {len(noticias)}")
        pagina += 1
        time.sleep(PAUSA)

    guardar_json(noticias)
    for numero, noticia in enumerate(noticias, start=1):
        print(f"[{numero}/{len(noticias)}] {noticia['titulo']}")
        extraer_contenido(noticia)
        guardar_json(noticias)
        time.sleep(PAUSA)

    return noticias


def main():
    print("Iniciando scraper de Diario Mendoza...")
    noticias = obtener_noticias()
    print(f"Noticias guardadas: {len(noticias)}")
    print(f"Archivo generado: {ARCHIVO_SALIDA}")


if __name__ == "__main__":
    main()
