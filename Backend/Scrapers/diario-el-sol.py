import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent.parent
URL_ARCHIVO = "https://www.elsol.com.ar/cultura/"
DOMINIO = "www.elsol.com.ar"
LIMITE = 10
ARCHIVO_SALIDA = BASE_DIR / "Actividades/diario-el-sol.json"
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


def obtener_imagen(img, pagina_url):
    """Obtiene la imagen de mayor resolución disponible."""
    if img is None:
        return None

    srcset = img.get("srcset") or img.get("data-srcset")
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

    for atributo in ("data-lazy-src", "data-src", "src"):
        valor = img.get(atributo)
        if valor and not valor.startswith("data:image"):
            return urljoin(pagina_url, valor)
    return None


def extraer_tarjetas(soup):
    """Extrae título, enlace, imagen y fecha de las notas del archivo."""
    noticias = []
    vistos = set()

    for tarjeta in soup.select("main#main article.post"):
        enlace = tarjeta.select_one(".entry-title a[href]")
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
        imagen = obtener_imagen(tarjeta.select_one(".post-thumbnail img"), URL_ARCHIVO)
        fecha = tarjeta.select_one("time.entry-date.published")

        noticias.append({
            "titulo": titulo,
            "link": link,
            "imagen": imagen,
            "contenido": None,
            "fecha_publicacion": fecha.get("datetime") if fecha else None,
            "fecha_creacion": datetime.now().strftime("%Y-%m-%d"),
        })

    return noticias


def obtener_contenido(soup):
    """Extrae el texto editorial del artículo, sin navegación ni widgets."""
    contenedor = soup.select_one(".entry-content")
    if not contenedor:
        return None

    for elemento in contenedor.select(
        "script, style, noscript, iframe, form, nav, "
        ".sharedaddy, .newspack_global_ad, .wp-block-newspack-ads-blocks-ad-unit"
    ):
        elemento.decompose()

    bloques = []
    for elemento in contenedor.select("h2, h3, h4, p, li, blockquote"):
        texto = re.sub(r"\s+", " ", elemento.get_text(" ", strip=True))
        if texto and (not bloques or bloques[-1] != texto):
            bloques.append(texto)

    contenido = "\n\n".join(bloques).strip()
    if not contenido:
        contenido = contenedor.get_text("\n", strip=True)
    return contenido or None


def extraer_contenido(noticia):
    """Completa el cuerpo y la imagen destacada de una noticia."""
    try:
        soup = obtener_soup(noticia["link"])
    except requests.RequestException as error:
        print(f"  Error al descargar la nota: {error}")
        return

    contenido = obtener_contenido(soup)
    if contenido:
        noticia["contenido"] = contenido

    imagen = (
        soup.select_one('meta[property="og:image"]')
        or soup.select_one(".main-content .post-thumbnail img")
    )
    if imagen:
        if imagen.name == "meta":
            url_imagen = imagen.get("content")
        else:
            url_imagen = obtener_imagen(imagen, noticia["link"])
        if url_imagen:
            noticia["imagen"] = urljoin(noticia["link"], url_imagen)

    fecha = soup.select_one("time.entry-date.published")
    if fecha and fecha.get("datetime"):
        noticia["fecha_publicacion"] = fecha["datetime"]


def guardar_json(noticias):
    """Guarda el avance en JSON UTF-8 después de cada nota."""
    ARCHIVO_SALIDA.parent.mkdir(parents=True, exist_ok=True)
    with ARCHIVO_SALIDA.open("w", encoding="utf-8") as archivo:
        json.dump(noticias, archivo, ensure_ascii=False, indent=2)


def obtener_noticias():
    """Recorre la paginación de WordPress hasta reunir el límite."""
    noticias = []
    vistos = set()
    pagina = 1

    while len(noticias) < LIMITE:
        url = URL_ARCHIVO if pagina == 1 else urljoin(
            URL_ARCHIVO, f"page/{pagina}/"
        )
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
    print("Iniciando scraper de Diario El Sol...")
    noticias = obtener_noticias()
    print(f"Noticias guardadas: {len(noticias)}")
    print(f"Archivo generado: {ARCHIVO_SALIDA}")


if __name__ == "__main__":
    main()
