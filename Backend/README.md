# Ejecutar GitHub Actions con Cronojobs

## Flujo de noticias

El proceso se inicia desde `main.py`: ejecuta los scrapers existentes y categoriza
cada noticia nueva en una llamada individual a IA. Las noticias
categorizadas se archivan en `data_procesados.json` con sus datos originales y
los campos de categoría (`esActividad`, `fechaCaducidadActividad`,
`fechasActividad`, `resumen`, `status` y `orden`, además de los campos heredados).
El contrato de categorización está definido en `Promp Categorizacion Noticias.txt`
y el contrato de puntuación en `Promp Ordenamiento Noticias.txt`. Si una respuesta
de categorización no cumple sus tipos o formatos, el registro queda como
`SIN_CATEGORIZAR` para volver a intentarse en una ejecución posterior.

Cuando hay noticias nuevas categorizadas, una sola llamada de puntuación recibe
solo título, resumen y fecha próxima de las actividades categorizadas que todavía
no caducaron. La IA puntúa atractivo de 1 a 100: conciertos y eventos presenciales
juveniles reciben mayor prioridad; después, propuestas para familias. El programa
calcula `atractivo × 4 + bonus_fecha` (bonus de 0 a 12 según cercanía), así la
fecha suma prioridad pero pesa menos que el atractivo. Las caducadas quedan al
final. Si no hay nuevas noticias categorizadas, no se llama a IA ni se cambia el
orden.

La categorización y el ordenamiento usan `gemini-3.5-flash-lite` mediante la
Gemini API de Google. El modelo figura en el nivel gratuito; el proyecto debe ser
elegible y respetar sus cuotas. El cliente reutiliza `API_TOKEN` desde el entorno
o el `.env` local; esa variable debe contener una clave de Google AI Studio. Las
respuestas JSON se reciben completas y se validan antes de guardar.

Cronojobs permite activar el workflow `schedule.yml` del repositorio `DiegoCC14/AppMendozaSolYVino` mediante la API de GitHub.

## Configuración

- **Método:** `POST`
- **URL:**

  ```text
  https://api.github.com/repos/DiegoCC14/AppMendozaSolYVino/actions/workflows/schedule.yml/dispatches
  ```

- **Headers:**

  | Key | Value |
  |---|---|
  | `Authorization` | `Bearer TU_TOKEN_DE_GITHUB` |
  | `Accept` | `application/vnd.github+json` |
  | `X-GitHub-Api-Version` | `2026-03-10` |
  | `Content-Type` | `application/json` |

- **Body (JSON):**

  ```json
  {
    "ref": "main"
  }
  ```

## Crear el token de GitHub

1. Entrar en [GitHub → Developer settings → Personal access tokens](https://github.com/settings/personal-access-tokens).
2. Crear un **Fine-grained token** limitado al repositorio `AppMendozaSolYVino`.
3. En permisos del repositorio, seleccionar **Actions: Read and write**.
4. Usar el token en el header `Authorization` como `Bearer TU_TOKEN_DE_GITHUB`.

No publiques ni compartas el token.

## Prueba

**Recordatorio:** en Postman hay una demo de la solicitud para probar la configuración antes de programarla en Cronojobs.

Después de ejecutar la tarea, revisar la pestaña [Actions del repositorio](https://github.com/DiegoCC14/AppMendozaSolYVino/actions) para verificar que se inició el workflow.
