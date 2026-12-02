import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent.parent
URL_ARCHIVO = "https://www.diariouno.com.ar/espectaculos"
DOMINIO = "www.diariouno.com.ar"
LIMITE = 10
ARCHIVO_SALIDA = BASE_DIR / "Actividades/diario-uno.json"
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
    """Obtiene la URL de una imagen del listado o de una noticia."""
    if img is None:
        return None

    srcset = img.get("srcset") or img.get("data-srcset")
    if srcset:
        candidatos = []
        for opcion in srcset.split(","):
            partes = opcion.strip().split()
            if not partes:
                continue
            ancho = 0
            if len(partes) > 1:
                coincidencia = re.search(r"(\d+)w", partes[1])
                if coincidencia:
                    ancho = int(coincidencia.group(1))
            candidatos.append((ancho, partes[0]))
        if candidatos:
            return urljoin(pagina_url, max(candidatos)[1])

    for atributo in ("data-td-src-property", "data-src", "src"):
        valor = img.get(atributo)
        if valor and not valor.startswith("data:image"):
            return urljoin(pagina_url, valor)
    return None


def extraer_tarjetas(soup):
    """Extrae título, enlace e imagen de las tarjetas de Espectáculos."""
    noticias = []
    vistos = set()

    for tarjeta in soup.select('main[role="main"] article'):
        # Evita incluir las recomendaciones laterales del sitio.
        if tarjeta.find_parent("aside"):
            continue

        enlace = tarjeta.select_one("h2.title a[href]")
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
        imagen = extraer_imagen(tarjeta.select_one("figure img"), URL_ARCHIVO)
        noticias.append({
            "titulo": titulo,
            "link": link,
            "imagen": imagen,
            "contenido": None,
            "fecha_publicacion": None,
            "fecha_creacion": datetime.now().strftime("%Y-%m-%d"),
        })

    return noticias


def obtener_news_article(soup):
    """Lee el objeto NewsArticle de los scripts JSON-LD."""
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
    """Completa la noticia con el cuerpo y sus metadatos editoriales."""
    try:
        soup = obtener_soup(noticia["link"])
    except requests.RequestException as error:
        print(f"  Error al descargar la noticia: {error}")
        return

    datos = obtener_news_article(soup)
    cuerpo = datos.get("articleBody")

    if not cuerpo:
        contenedores = soup.select(".article-content .cuerpo")
        bloques = []
        for contenedor in contenedores:
            for elemento in contenedor.select("p, h2, h3, li"):
                if elemento.find_parent(class_="ignore-parser"):
                    continue
                texto = re.sub(r"\s+", " ", elemento.get_text(" ", strip=True))
                if texto and (not bloques or bloques[-1] != texto):
                    bloques.append(texto)
        cuerpo = "\n\n".join(bloques)

    if cuerpo:
        noticia["contenido"] = re.sub(r"\s+", " ", cuerpo).strip()

    fecha = datos.get("datePublished") or datos.get("dateCreated")
    if not fecha:
        fecha_tag = soup.select_one(".article-date time[datetime]")
        fecha = fecha_tag.get("datetime") if fecha_tag else None
    if fecha:
        noticia["fecha_publicacion"] = fecha

    imagenes = datos.get("image")
    if isinstance(imagenes, list) and imagenes:
        primera = imagenes[0]
        imagen = primera.get("url") if isinstance(primera, dict) else primera
    elif isinstance(imagenes, dict):
        imagen = imagenes.get("url")
    else:
        imagen = imagenes

    if not imagen:
        meta = soup.select_one('meta[property="og:image"]')
        imagen = meta.get("content") if meta else None
    if imagen:
        noticia["imagen"] = urljoin(noticia["link"], imagen)

    autor = datos.get("author")
    if isinstance(autor, dict):
        noticia["autor"] = autor.get("name")
    elif isinstance(autor, list):
        noticia["autor"] = ", ".join(
            item["name"] for item in autor
            if isinstance(item, dict) and item.get("name")
        ) or None


def guardar_json(noticias):
    """Guarda el progreso en JSON con codificación UTF-8."""
    ARCHIVO_SALIDA.parent.mkdir(parents=True, exist_ok=True)
    with ARCHIVO_SALIDA.open("w", encoding="utf-8") as archivo:
        json.dump(noticias, archivo, ensure_ascii=False, indent=2)


def obtener_noticias():
    """Recorre las rutas /espectaculos/N hasta alcanzar el límite."""
    noticias = []
    vistos = set()
    pagina = 0

    while len(noticias) < LIMITE:
        url = URL_ARCHIVO if pagina == 0 else f"{URL_ARCHIVO}/{pagina}"
        print(f"Consultando página {pagina + 1}: {url}")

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
    print("Iniciando scraper de Diario UNO...")
    noticias = obtener_noticias()
    print(f"Noticias guardadas: {len(noticias)}")
    print(f"Archivo generado: {ARCHIVO_SALIDA}")


if __name__ == "__main__":
    main()
