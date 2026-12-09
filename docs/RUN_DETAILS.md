# Detalles de ejecución: versiones, modelos, proveedores, tiempos y costos

Todo lo que figura aquí se ha leído de los artefactos del proyecto o se ha medido directamente. Lo que no está registrado se indica como tal.

## 1. Ejecución oficial vigente

| Campo | Valor | Fuente |
|---|---|---|
| Índice de la Fase 6 | `run_index.0eea8c2502bf9424.json` (esquema 1.1.0) | `outputs/phase6_reproducibility/` |
| `content_hash` del índice | `0eea8c2502bf9424b83d82309b0c7ccd45e275c1e9a8fa29b18ddd42ae329de3` | índice de ejecución |
| Determinismo de la Fase 6 | 2 ejecuciones con hashes idénticos; Fases 4 y 5 no reejecutadas | `determinism` del índice |
| Manifiesto de Fases 4–5 | generado `2026-12-09T10:48:05Z`, esquema 1.0.0 | `outputs/run_manifest.json` |
| Dossiers | `deliverables/0eea8c2502bf9424/en/`: 12 archivos (5 dossiers en JSON y Markdown, más el resumen de colección en ambos formatos); no se incluyen en el repositorio público | `deliverables/` |
| Corpus | 5 artículos, 36 documentos, 53 referencias a conjuntos de datos, 303 afirmaciones | `ResultsRepository` |

### Generadores y su código

| Fase | Generador | Código (SHA-256) |
|---|---|---|
| 4 | `heuristic_v1` (`src.claim_extractor`) | `src/claim_extractor.py` `6c434e28a684863ea0f575d654c17cd1911b39bba9450c46c15a732c0b947926` |
| 4–5 | persistencia | `src/artifact_store.py` `a725c58eef3682dbe51814bf661b93d80e0a872b45e42c1c3a6a93dc87b0a017` |
| 5 | `deterministic_v1` (`src.evidence_verifier`) | `src/evidence_verifier.py` `6e1856c457c636d870a340c40484cc0aa9a020dfe7f30625bd8b8273ee2ae3a9` |
| 5 | perfiles de datos | `config/starter_dataset_profiles.json` `2afb035177df32b70a7fd0ea3ab7e108da1bbd588a6671af75cd2fcb91c54960` |
| 6 | `deterministic_phase6_v1` | 8 módulos con hash en `generator.modules` del índice (`reproducibility_*`, `reproduction_*`, `tolerance_policy`) |

Los hashes de `src/claim_extractor.py`, `src/evidence_verifier.py` y `config/starter_dataset_profiles.json` coinciden con los archivos actuales del repositorio (comprobado con `sha256sum`).

### Entorno registrado

Según `environment` de `outputs/run_manifest.json`:

| Componente | Versión |
|---|---|
| Python | 3.15.2 |
| `pypdf` | 7.3.1 |
| `openpyxl` | 3.1.5 |
| `xlrd` | 2.0.2 |
| `rdata` | 1.1.0 |

Además, en el entorno de pruebas: `python-docx` 1.2.0 y `pytest` 9.2.0.

Sistema de la máquina de referencia: Windows 11 (10.0.26300), procesador Intel64 Family 6 Model 140, 8 CPU lógicas.

## 2. Modelos y proveedores

**Ninguno.** El pipeline no usa modelos de lenguaje ni de aprendizaje automático, ni servicios en la nube. Comprobado en el código:

- Ningún módulo de `src/` ni de `eval/` importa bibliotecas de red (`requests`, `httpx`, `urllib.request`, `google`).
- Ningún módulo lee variables de entorno ni archivos `.env` (`os.environ`, `getenv`, `dotenv`).
- `GEMINI_CLAIM_RESPONSE_SCHEMA` y `GEMINI_VERIFICATION_RESPONSE_SCHEMA` son solo esquemas JSON para una integración futura; no hay ningún adaptador que los use.
- `.env.example` declara `GEMINI_API_KEY`, pero ningún código la lee.
- El entorno virtual tiene instalado `google-genai` 3.8.0, pero ningún módulo del proyecto lo importa.
- Los dossiers se escriben con plantillas fijas: «no free-form generation and no language model» (`src/dossier_rules.py`).

Lo que se identifica como «modelo» o «backend» en los artefactos son reglas deterministas: `heuristic_v1`, `deterministic_v1` y `deterministic_phase6_v1`.

## 3. Tiempos medidos

**La duración de la ejecución oficial no está registrada**: los artefactos guardan la fecha de generación, no la duración. Los tiempos siguientes se midieron el 2026-12-09 en la máquina de referencia, con `time.perf_counter`, ejecutando el pipeline completo sobre una copia de `Data/` en un directorio temporal:

| Etapa | Segundos |
|---|---|
| Inventario | 0,05 |
| Fase 4 (extracción) | 12,84 |
| Fase 5 (verificación) | 3,67 |
| Persistencia | 0,39 |
| Fase 6 (incluye la doble ejecución de control) | 1,45 |
| Carga de `ResultsRepository` | 0,83 |
| Dossiers | 15,40 |
| **Total** | **34,63** |

Esa ejecución produjo 5 artículos y 303 afirmaciones.

| Otra medición | Resultado |
|---|---|
| Análisis subido desde «Nuevo análisis»: 1 PDF (copia de Strittmatter 1993) + 1 archivo de código | 1,11 s y 2,57 s en dos ejecuciones (`duration_seconds` del trabajo), 13 afirmaciones y 4 archivos de dossier |
| Suite de pruebas completa (`python -B -m pytest -q -p no:cacheprovider`), antes de la revisión científica (P0) | 316 superadas en 141,77 s |
| Suite completa en el proyecto local tras P0 (con `Data/`, `outputs/` y `eval/`) | 366 superadas en 144,85 s |
| Copia limpia con solo los archivos publicados, sin `Data/` ni `outputs/` | 265 superadas, 31 omitidas y 13 fallidas (pruebas que requieren el corpus) en 27,95 s |
| Copia limpia con `Data/` y `outputs/` regenerados con el comando del README | 308 superadas y 1 omitida en 123,72 s; el pipeline tardó 27,7 s |

Son mediciones únicas en una sola máquina, sin repeticiones ni análisis estadístico; sirven como orden de magnitud.

## 4. Costos

- **Costos de cómputo del pipeline:** no hay llamadas a API de pago ni a servicios externos (§2), así que ejecutarlo no genera costos de uso de modelos ni de proveedores. Solo consume el cómputo local medido en §3.
- **Costos de desarrollo** (herramientas, asistentes o servicios usados para construir el proyecto): **no están registrados** en el repositorio.

## 5. Reproducibilidad de la regeneración

Al regenerar el pipeline completo sobre una copia de `Data/` (2026-12-09):

| Elemento | Resultado |
|---|---|
| Afirmaciones | 303, igual que la ejecución oficial |
| Artefactos de las Fases 4 y 5 | `content_hash` idéntico en 4 de 5 artículos |
| Artefactos de la Fase 6 | Idénticos en 4 de 5 artículos |
| Mathys 2019 | Difiere por un aviso de `pypdf` con una dirección de memoria; sus afirmaciones son idénticas ([KNOWN_FAILURES.md, KF-2](KNOWN_FAILURES.md#kf-2-hash-de-la-fase-4-no-reproducible-entre-procesos-y-ambiguousrunerror-al-repetir-el-pipeline)) |
| Índice de ejecución | Distinto por la diferencia anterior: `28ebbaa554ab2d48` frente a `0eea8c2502bf9424` |
| Dossiers regenerados a partir de los artefactos oficiales | Idénticos byte a byte a los 12 publicados |
