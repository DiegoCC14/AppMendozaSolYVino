# AGENTS.md

## Objetivo del proyecto

Este repositorio reúne automatizaciones de scraping y procesamiento de información para la aplicación Mendoza Sol y Vino. Los cambios deben conservar la compatibilidad entre los scrapers, los archivos JSON generados y el proceso principal que consolida los datos.

## Estructura del repositorio

- `Scrapers/`: contiene los web scrapers. Mantener cada fuente y su lógica de extracción separadas cuando sea posible.
- `Actividades/`: contiene archivos `.json` de actividades. Preservar la estructura y los campos que ya utiliza el proyecto.
- `Documentos/`: documentación y archivos de referencia del proyecto.
- `.github/`: configuración de GitHub, incluidos los workflows de Actions. Revisar sus permisos, disparadores y pasos antes de modificarlos.
- `main.py` (puede verse como `main` si Windows oculta las extensiones): **punto único de entrada y orquestador del proceso**. La ejecución completa del proyecto se inicia desde este archivo; allí se coordina el orden de los scrapers y el procesamiento/consolidación de sus resultados.
- `serviceIA.py`: servicio de clasificación y enriquecimiento con IA. Mantener aquí la integración con el modelo y procesar las noticias en lotes de hasta 10 registros por llamada.
- `data.json` (puede verse como `data` si Windows oculta las extensiones): archivo JSON consolidado, si ese es el nombre completo que figura en el repositorio. No cambiar su estructura sin verificar quién lo consume.
- `data_procesados.json`: archivo de control con las noticias clasificadas correctamente por la IA, incluidas las rechazadas por relevancia. Usarlo para evitar volver a procesar una noticia.
- `requirements.txt` (puede verse como `requirements`): dependencias de Python.
- `config.json`: configuración general del proceso. La clave `reintentos` define cuántos reintentos adicionales se permiten para cada scraper después de un primer intento fallido.
- `.env`: configuración local y posibles secretos. Nunca mostrar sus valores, copiarlos a logs ni agregarlos al código.
- `Promp Filtro Noticias`: archivo de texto con instrucciones relacionadas con el filtrado de noticias. Revisar el contenido existente antes de cambiar el comportamiento del filtro.
- `Diagrama Flujos`: diagrama de flujos del proyecto. Mantenerlo actualizado cuando un cambio altere de forma significativa el flujo general.
- `.idea/`: configuración del IDE. Evitar cambios no relacionados con la tarea.
- `README.md` (puede verse como `README`): documentación general del repositorio.

Los nombres anteriores reflejan la estructura visible del proyecto. Antes de crear, mover o renombrar archivos, confirmar sus nombres y extensiones reales en el repositorio.

## Flujo de ejecución del proyecto

- La ejecución del proceso se inicia desde `main.py`. No asumir que los scrapers deben ejecutarse de forma independiente ni convertirlos en puntos de entrada alternativos.
- `main.py` es responsable de coordinar la secuencia de ejecución de los módulos de `Scrapers/` y las tareas posteriores de procesamiento/consolidación. Importar cada scraper como módulo del paquete `Scrapers` y llamar a su función `main()`; no ejecutarlo en un proceso hijo ni mediante una ruta de archivo.
- Los scrapers deben conservar la responsabilidad de extraer y preparar los datos de sus respectivas fuentes; evitar trasladar la orquestación general a los scrapers.
- Si se incorpora un scraper nuevo, integrarlo en el flujo de `main.py` siguiendo el patrón existente, incluidos el manejo de errores y el tratamiento de sus resultados. No basta con crear el script.
- Ejecutar cada scraper dentro de su propio bloque `try/except`: cargarlo mediante `importlib.import_module("Scrapers.<nombre>")` y llamar a `main()`. Algunos nombres de archivo contienen guiones; conservar sus nombres reales al formar el nombre del módulo. No usar `subprocess`, `runpy` ni cargar scrapers por ruta con `spec_from_file_location`. Aplicar la política de reintentos configurada en `config.json`. Un error en un scraper no debe impedir automáticamente que se intenten ejecutar los demás, salvo que el flujo actual tenga una dependencia explícita que lo requiera.
- Leer `config.json` desde `main.py` para obtener `reintentos`; no duplicar el número de reintentos como constante en cada scraper. Validar que el archivo sea JSON válido y que `reintentos` sea un entero no negativo. Si falta la configuración o no es válida, informar del problema claramente y aplicar un valor predeterminado solo si el usuario o el diseño del proyecto lo ha definido.
- Cuando se modifica la ejecución automática, revisar que GitHub Actions invoque `main.py` y no ejecutar un scraper individual salvo que el usuario lo solicite expresamente.
- La actualización de `data.json` y `data_procesados.json` debe respetar el procedimiento de `main.py`; el archivo de control conserva todas las clasificaciones válidas y evita reprocesar noticias.

## Flujo funcional obligatorio (según `Diagrama Flujos`)

Respetar esta secuencia de extremo a extremo. Antes de implementar cambios, contrastar los nombres de las funciones con el código real, porque `getData()`, `getDataIA()` y `saveData()` representan responsabilidades del diagrama y no necesariamente nombres literales ya existentes.

1. **Leer los datos almacenados:** cargar `data.json` y `data_procesados.json` antes de procesar noticias. Mantener ambos conjuntos disponibles durante todo el proceso y no sobrescribirlos todavía.
2. **Ejecutar los scrapers desde `main.py`:** pasarles el conjunto de datos de referencia y el acumulado de nuevos registros según la interfaz ya implementada. El orden mostrado en el diagrama es `godoy-cruz`, `mendoza` y `guaymallen`; conservarlo salvo que el código actual o una instrucción explícita indique otra cosa. Cada scraper se ejecuta dentro de su propio `try/except` y utiliza `config.json` → `reintentos` (tres reintentos adicionales por defecto). Si uno falla después de agotar los reintentos, registrar el fallo y continuar con los siguientes cuando sea seguro.
3. **Acumular solo registros nuevos:** los scrapers deben añadir al conjunto `newData` los registros que no existan ya en `Data.json`, aplicando el criterio de identidad del proyecto. El diagrama señala `id=link`; verificar el esquema real y usar el enlace como identificador cuando corresponda. No considerar un error una respuesta válida sin resultados.
4. **Procesar los nuevos registros con IA:** después de los scrapers, excluir las noticias ya presentes en `data_procesados.json` o `data.json` y enviar solo las restantes a `serviceIA.py`. Limitar cada llamada a un máximo de 10 noticias, permitir hasta 5 llamadas simultáneas y no superar 30 llamadas en cualquier período de 60 segundos. Esperar a que terminen todos los lotes antes de combinar o guardar. Aplicar `config.json` → `reintentos` ante fallos de llamada. La respuesta debe incluir todos los atributos requeridos; descartar individualmente cualquier resultado incompleto sin descartar los resultados válidos del mismo lote.
5. **Archivar todas las clasificaciones válidas:** agregar cada noticia clasificada correctamente a `data_procesados.json`, incluidas las que la IA rechazó por relevancia. No volver a enviar esas noticias a la IA en ejecuciones futuras.
6. **Actualizar el resultado final:** agregar a `data.json` las noticias relevantes del archivo procesado, evitando duplicados y conservando los datos existentes ante fallos de una fuente o de IA.
7. **Guardar al final:** validar y persistir ambos archivos después de terminar la clasificación. Guardar primero `data_procesados.json` para evitar reprocesar noticias si falla la escritura de `data.json`.
7. **Finalizar:** informar el resultado y los errores por fuente de forma clara. Un fallo individual no debe provocar que se pierdan los datos previamente almacenados.

No cambiar el orden lógico del flujo: **leer datos → ejecutar/acumular scrapers → enriquecer y filtrar con IA → combinar → guardar**. No guardar `newData` como si fuera el conjunto consolidado ni sobrescribir `Data.json` con una extracción parcial.

## Reglas generales de trabajo

1. Antes de modificar código, inspeccionar los archivos involucrados y cómo se relacionan con `main.py`, los scrapers y los JSON de salida.
2. Hacer el cambio mínimo que resuelva la tarea. No reescribir módulos completos ni refactorizar otras partes sin necesidad.
3. Mantener Python y las dependencias compatibles con la versión y el entorno ya configurados en el proyecto. No actualizar paquetes por iniciativa propia.
4. Reutilizar funciones y patrones existentes si son adecuados. Evitar duplicar lógica de extracción, normalización, fechas o escritura de JSON.
5. No inventar campos, fuentes, URLs, fechas ni resultados. Si una fuente no entrega un dato, respetar el tratamiento de valores ausentes usado por el proyecto.
6. No eliminar ni sobrescribir archivos de datos, resultados previos o cambios del usuario sin una razón explícita y comprobada.
7. No ejecutar operaciones destructivas de Git ni realizar commits, pushes o publicaciones externas salvo que la tarea lo solicite expresamente.
8. Al finalizar, resumir los archivos modificados, el comportamiento cambiado y las comprobaciones realizadas. Indicar claramente cualquier prueba que no se haya podido ejecutar.

## Reglas para los scrapers (`Scrapers/`)

- Mantener cada scraper enfocado en la fuente que le corresponde y conservar su formato de salida existente. Cada scraper debe exponer `main()` para que `main.py` pueda importarlo desde el paquete `Scrapers` e invocarlo.
- Tratar los scrapers como componentes invocados por `main.py`, no como orquestadores del proyecto. Mantener un punto de entrada independiente solo si el diseño actual ya lo necesita o el usuario lo solicita.
- Comprobar selectores, paginación, enlaces y posibles cambios del sitio antes de asumir que una extracción vacía significa que no hay contenido.
- Manejar de forma explícita errores de red, respuestas HTTP inesperadas, HTML ausente y cambios en la estructura de las páginas.
- El control de reintentos se realiza por scraper desde el orquestador (`main.py`): ante una excepción, registrar qué scraper falló y el número de intento, y volver a llamar a `main()` hasta agotar `config.json` → `reintentos`. La carga se hace con importación de módulos; no lanzar procesos separados para ejecutar los scripts.
- Interpretar `reintentos: 3` como un máximo de tres reintentos adicionales al intento inicial (hasta cuatro intentos totales por scraper). Si se agotan los reintentos, registrar el fallo y continuar con los demás scrapers cuando sea seguro hacerlo. No tratar una extracción vacía válida como una excepción ni reintentarla automáticamente, salvo que la lógica existente determine que representa un fallo.
- Añadir tiempos de espera razonables y evitar solicitudes repetitivas innecesarias.
- No confundir un fallo de una fuente con un resultado legítimo de cero noticias o actividades.
- Normalizar espacios y texto sin eliminar información relevante. Conservar las URLs de origen cuando el esquema existente las incluya.
- No añadir credenciales, cookies privadas ni tokens en el código fuente.

## Reglas para JSON y consolidación de datos

- Antes de editar un JSON, inspeccionar ejemplos reales y conservar su esquema, tipos de datos y convenciones de nombres.
- Escribir JSON válido en UTF-8. No agregar comentarios ni comas finales, porque no forman parte del formato JSON estándar.
- Mantener `config.json` como JSON válido y preservar la clave `reintentos`; si se agregan otros parámetros, no cambiar su significado.
- Validar los archivos JSON después de generarlos o modificarlos.
- Mantener `data_procesados.json` versionado y persistido por GitHub Actions para evitar reprocesar noticias entre ejecuciones.
- Evitar duplicados de acuerdo con el criterio de identidad que ya utiliza el proyecto. Si la consolidación actual compara títulos, no cambiar silenciosamente ese criterio; considerar diferencias de mayúsculas, espacios o títulos vacíos según los datos reales.
- No descartar un registro válido solo porque falte un campo opcional. Seguir las reglas existentes para datos incompletos.
- No reemplazar todo el archivo consolidado con una extracción parcial si una fuente falló. Preservar el comportamiento actual y hacer explícitos los errores.
- Mantener consistentes las fechas y la zona horaria utilizadas por el proyecto. No introducir identificadores de zona horaria inventados ni conversiones de fecha implícitas.

## Filtrado y uso de modelos de IA

- Leer el prompt y el código que consume la respuesta del modelo antes de cambiar las instrucciones de clasificación.
- Realizar las llamadas al modelo desde `serviceIA.py`, en lotes de hasta 10 registros, con un máximo de 5 llamadas simultáneas y un límite móvil de 30 llamadas por minuto. Esperar a que finalicen todos los lotes antes de devolver el acumulado. Usar `config.json` → `reintentos` intentos adicionales ante fallos de llamada. Validar los atributos de cada respuesta por separado; descartar un resultado incompleto sin perder los demás resultados válidos del lote. Conservar el vínculo de cada respuesta con su noticia de origen.
- Si el sistema espera JSON, exigir y validar JSON parseable; no asumir que la respuesta del modelo siempre cumple el formato solicitado.
- Validar tipos y campos esperados antes de guardar resultados. Manejar respuestas vacías, texto adicional, errores de API y campos ausentes.
- Distinguir los datos obtenidos de la fuente de los resúmenes o clasificaciones generados por IA. No presentar inferencias del modelo como hechos confirmados.
- No agregar claves de API al repositorio ni imprimirlas en la consola.

## GitHub Actions (`.github/`)

- Inspeccionar el workflow completo antes de cambiar eventos `schedule`, `workflow_dispatch`, permisos o pasos de escritura al repositorio.
- El workflow debe iniciar el proceso a través de `main.py`, que coordina la ejecución de los scrapers; no cambiarlo para ejecutar un scraper aislado salvo petición expresa.
- Al guardar los resultados de cada ejecución, incluir `data_procesados.json` junto con `Actividades/` y `data.json`.
- No modificar la frecuencia de ejecución, los disparadores, los permisos ni la estrategia de commits si la tarea no lo requiere.
- Usar secretos de GitHub para credenciales; nunca incluir tokens en YAML, scripts, salidas de consola o archivos versionados.
- Asegurar que los pasos fallen con mensajes útiles cuando una tarea crítica no se complete.
- Tener en cuenta que los workflows pueden ejecutarse en un entorno limpio: instalar las dependencias declaradas y no depender de archivos locales que no estén versionados o generados durante la ejecución.

## Seguridad y configuración

- Tratar `.env` y cualquier archivo con credenciales como información privada.
- No imprimir el contenido de secretos ni incluirlo en ejemplos, informes, pruebas o commits.
- Si una variable de entorno necesaria no existe, informar qué nombre de variable falta, nunca su valor.
- No cambiar configuración de producción ni realizar llamadas externas con efectos secundarios sin autorización explícita.

## Comprobaciones antes de terminar

Elegir las comprobaciones que correspondan al cambio y al entorno disponible:

1. Validar sintaxis de Python en los módulos modificados.
2. Parsear con la biblioteca estándar los JSON modificados o generados.
3. Ejecutar pruebas existentes relacionadas con el cambio, si las hay.
4. Cuando sea seguro y necesario, ejecutar el proceso o scraper afectado y revisar los registros y el resultado.
5. Revisar el diff para confirmar que no se incluyeron secretos, archivos temporales ni cambios ajenos a la tarea.

No afirmar que las pruebas pasaron si no se ejecutaron. Si una prueba requiere red, credenciales o servicios externos que no están disponibles, indicarlo.

## Prioridades ante instrucciones en conflicto

- Seguir las instrucciones explícitas del usuario para la tarea actual, respetando siempre los requisitos de seguridad.
- Conservar el comportamiento existente salvo que el cambio solicitado requiera modificarlo.
- Si falta información importante sobre un esquema, una fuente o una regla de negocio, inspeccionar los archivos de referencia antes de decidir; no completar los huecos mediante suposiciones.
