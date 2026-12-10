# Detalles de ejecución: versiones, modelos, proveedores, tiempos y costes

Todo lo que figura aquí se ha leído de los resultados del proyecto o se ha medido directamente. Lo que no está registrado se indica como tal.

## Resumen

| Pregunta | Respuesta |
|---|---|
| Modelos utilizados | **Ninguno.** El sistema se basa en reglas deterministas versionadas: `heuristic_v1` (extracción), `deterministic_v1` (verificación) y `deterministic_phase6_v1` (reproducibilidad) |
| Proveedores de API externos | **Ninguno.** No hay llamadas de red ni claves de API |
| Tiempo para la colección inicial (5 artículos) | **31–32 s** con un solo comando, unos **6,3 s por artículo** |
| Coste por colección | **0 en servicios externos.** Solo consume cómputo local (§4) |
| Comando | `python -m src.run_review <carpeta_de_artículos>` |

## 1. Versiones

### Software

| Componente | Versión | Uso |
|---|---|---|
| Python | 3.15.2 | Intérprete |
| `pypdf` | 7.3.1 | Lectura de PDF |
| `openpyxl` | 3.1.5 | Lectura de `.xlsx` |
| `xlrd` | 2.0.2 | Lectura de `.xls` |
| `rdata` | 1.1.0 | Lectura de `.rda` / `.rdata` |
| `python-docx` | 1.2.0 | Lectura de `.docx` (también la usan las pruebas) |
| `pytest` | 9.2.0 | Pruebas |

Son las versiones de `requirements.txt`, con las que se generaron y probaron los resultados. Solo se ha probado en Windows 11.

### Reglas y su código

| Etapa | Regla | Huella del código usado en la ejecución oficial (SHA-256) |
|---|---|---|
| Extracción | `heuristic_v1` (`src/claim_extractor.py`) | `6c434e28a684863ea0f575d654c17cd1911b39bba9450c46c15a732c0b947926` |
| Persistencia | `src/artifact_store.py` | `a725c58eef3682dbe51814bf661b93d80e0a872b45e42c1c3a6a93dc87b0a017` |
| Verificación | `deterministic_v1` (`src/evidence_verifier.py`) | `6e1856c457c636d870a340c40484cc0aa9a020dfe7f30625bd8b8273ee2ae3a9` |
| Perfiles de datos | `config/starter_dataset_profiles.json` | `2afb035177df32b70a7fd0ea3ab7e108da1bbd588a6671af75cd2fcb91c54960` |
| Reproducibilidad | `deterministic_phase6_v1` | 8 módulos con su huella registrada en el índice de ejecución |

Cada resultado guarda la huella del código que lo produjo. Si el código cambia, el resultado se detecta como obsoleto.

### Ejecución oficial de la colección inicial

| Campo | Valor |
|---|---|
| Índice de ejecución | `run_index.0eea8c2502bf9424.json` (esquema 1.1.0) |
| Huella del índice | `0eea8c2502bf9424b83d82309b0c7ccd45e275c1e9a8fa29b18ddd42ae329de3` |
| Control de determinismo | 2 construcciones con huellas idénticas |
| Corpus | 5 artículos, 36 documentos, 53 referencias a conjuntos de datos, 303 afirmaciones |
| Dossiers | 5 dossiers (JSON y Markdown) y el resumen de la colección (JSON y Markdown) |

## 2. Modelos y proveedores

**Ninguno.** Comprobado en el código:
- ningún módulo importa bibliotecas de red (`requests`, `httpx`, `urllib.request`);
- ningún módulo lee variables de entorno ni archivos `.env`;
- los dossiers se escriben con plantillas fijas y textos literales de los resultados, sin redacción libre.

El código aportado por los artículos se inventaría, pero **nunca se ejecuta**.

## 3. Tiempos medidos

### Colección inicial con un solo comando

Medido el 2026-12-10 en la máquina de referencia con `python -m src.run_review` sobre el ZIP oficial descomprimido (5 artículos, 38 archivos, 45 MB), sin otros procesos activos. Dos ejecuciones:

| Etapa | Ejecución 1 (s) | Ejecución 2 (s) |
|---|---|---|
| Copia aislada de la carpeta | 1,4 | 0,7 |
| Inventario | 0,5 | 0,5 |
| Extracción de afirmaciones | 7,1 | 6,2 |
| Verificación | 3,6 | 3,2 |
| Persistencia | 0,4 | 0,4 |
| Reproducibilidad | 1,4 | 1,7 |
| Dossiers y resumen de la colección | 16,7 | 19,4 |
| **Total** | **31,1** | **32,1** |
| **Por artículo** | **6,2** | **6,4** |

Las dos ejecuciones produjeron los mismos resultados que la ejecución oficial: 303 afirmaciones; 4 `Verified`, 0 `Contradicted` y 299 `Cannot be assessed`.

La etapa más costosa es la de los dossiers, porque cada cita se valida contra el documento original antes de escribirla. El artículo más pesado (Mathys 2019: PDF de 13,7 MB y hojas de cálculo de 24 MB) concentra la mayor parte del tiempo de lectura.

### Otras mediciones

| Medición | Resultado |
|---|---|
| Un artículo de 5 páginas sin datos (copia de Strittmatter 1993) | 1,0 a 1,6 s de procesamiento |
| Análisis subido desde «Nuevo análisis» (1 PDF y 1 archivo de código) | 1,1 s y 2,6 s en dos ejecuciones |
| Suite completa de pruebas, con el corpus presente | 396 superadas en 152,3 s |

Máquina de referencia: Windows 11 (10.0.26300), procesador Intel64 Family 6 Model 140, 8 CPU lógicas. Son mediciones en una sola máquina y sin análisis estadístico: sirven como orden de magnitud.

## 4. Costes

- **Ejecución:** no hay llamadas a servicios de pago ni a servicios externos, así que el coste por artículo y por colección en servicios externos es **0**. Solo se consume el cómputo local medido en §3: unos 6 s de ejecución por artículo en un equipo de 8 CPU lógicas.
- **Infraestructura:** no necesita GPU, servidor ni conexión a internet una vez instaladas las dependencias.
- **Desarrollo:** los costes de desarrollo no están registrados.

## 5. Reproducibilidad de los resultados

Ejecutar la revisión de nuevo sobre la colección inicial da:

| Elemento | Resultado |
|---|---|
| Afirmaciones y veredictos | Idénticos a la ejecución oficial |
| Resultados de extracción y verificación | Huella idéntica en 4 de 5 artículos |
| Mathys 2019 | Sus afirmaciones son idénticas, pero la huella difiere por una advertencia del lector de PDF que contiene una dirección de memoria ([FAILURE_CASE.md, KF-2](FAILURE_CASE.md#2-kf-2-hash-no-reproducible-entre-procesos)) |
| Índice de ejecución | Distinto del oficial por la diferencia anterior |

Cada ejecución de `run_review` usa una carpeta nueva, así que esta diferencia no impide repetir la revisión ni abrir sus resultados.
