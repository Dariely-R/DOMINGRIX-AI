# Fallos conocidos

Solo se recogen fallos **comprobados**, con su reproducción y su estado. Todas las ejecuciones citadas se hicieron el 2026-12-09 con el código actual. En ningún caso se modificó el código, los datos ni los artefactos oficiales: las reproducciones escriben únicamente en directorios temporales.

| ID | Componente | Efecto | Estado |
|---|---|---|---|
| KF-1 | Fase 4, `heuristic_v1` | Omite, sin dejar rastro, una afirmación cuantitativa de un artículo sintético | Abierto, sin corregir |
| KF-2 | Fase 4, lectura de PDF | El hash del artefacto de Mathys 2019 cambia entre procesos; repetir el pipeline en la misma raíz provoca `AmbiguousRunError` | Abierto, sin corregir |

---

## KF-1. `heuristic_v1` omite una afirmación cuantitativa en un artículo sintético

### Qué ocurre

El artículo sintético de las pruebas de evaluación G2 (`_paper_pages`, en [tests/test_eval_g2.py:51](../tests/test_eval_g2.py#L51)) contiene en su sección de resultados frases cuantitativas como:

> In cohort 01 the rate was 1.1 percent among 11 of 90 cases.

Es una afirmación cuantitativa explícita: una tasa, con numerador y denominador. `heuristic_v1` lee bien el PDF y detecta sus secciones, pero **no extrae ninguna afirmación del artículo**: produce 0 afirmaciones, 0 candidatos rechazados y 0 avisos.

```
reader_status = ok
detected_sections = ['abstract', 'methods', 'results', 'figure_caption', 'discussion', 'references']
claims = 0, rejected_candidates = 0, warnings = 0
```

Por eso las pruebas del evaluador ([tests/test_eval_g2_closure.py](../tests/test_eval_g2_closure.py)) usan otro artículo sintético, `_rich_pages` (línea 37). Sus frases incluyen `%`, valores P, OR e intervalos de confianza, y con ellas el extractor sí emite afirmaciones.

### Por qué ocurre

En [src/claim_extractor.py](../src/claim_extractor.py), `HeuristicClaimBackend._evaluate_prose_sentence` (línea 1332) solo puntúa una frase de resultados como hallazgo si contiene un **verbo de hallazgo empírico** de una lista cerrada: `_EMPIRICAL_FINDING_PATTERNS`, línea 755, con formas como «observed», «was associated with» o «incidence … was». Que la frase contenga métricas no basta, salvo en pies de figura o tabla (línea 1486).

«the rate was …» no coincide con ningún patrón. Ninguna categoría puntúa, la mejor puntuación es 0, por debajo del umbral de 0,45 (línea 1507), y la función devuelve `None`. Esa salida **no se registra** como candidato rechazado ni como aviso, así que la omisión es invisible para la Fase 5, la Fase 6, los dossiers y la interfaz.

Hay un segundo factor: la expresión de métricas `_METRIC_EXPRESSION_RE` (línea 635) reconoce porcentajes solo con el símbolo `%`. «1.1 percent» no cuenta como métrica. Esto no causa la omisión por sí solo, pero baja la categoría cuando sí hay verbo empírico (variante E).

### Reproducción controlada

Una sola frase en una sección de resultados. Se ejecuta desde la raíz del repositorio y escribe solo en un directorio temporal:

```python
import tempfile
from pathlib import Path

from src.claim_extractor import ClaimExtractionConfig, extract_claims_for_collection
from tests.dossier_fixtures import write_pdf

VARIANTS = {
    "A": "In cohort 01 the rate was 1.1 percent among 11 of 90 cases.",
    "B": "In cohort 01 the rate was 1.1% among 11 of 90 cases.",
    "C": "In cohort 01 the rate was 1.1 percent among 11 of 90 cases (P = 0.02).",
    "D": "In cohort 01 we observed a rate of 1.1% among 11 of 90 cases.",
    "E": "In cohort 01 we observed a rate of 1.1 percent among 11 of 90 cases.",
    "F": "In cohort 01 the incidence of disease was 1.1% among 11 of 90 cases.",
}

for key, sentence in VARIANTS.items():
    with tempfile.TemporaryDirectory() as tmp:
        paper = Path(tmp) / "Data" / "AI_Robotix_Hackathon_Papers" / "01_Variant"
        paper.mkdir(parents=True)
        write_pdf(paper / "paper.pdf", [["Results", "", sentence, "", "Discussion", "",
                                         "These findings suggest a broader role for the pathway.", ""]])
        doc = extract_claims_for_collection(config=ClaimExtractionConfig(project_root=Path(tmp))).papers[0].documents[0]
        hits = [(c.category, round(c.confidence, 2)) for c in doc.claims if c.verbatim_text.startswith("In cohort")]
        print(key, hits or "omitida", f"rechazadas={len(doc.rejected_candidates)} avisos={len(doc.warnings)}")
```

Salida observada:

| Variante | ¿Métrica reconocida? | ¿Verbo empírico? | Resultado |
|---|---|---|---|
| A, frase original («percent») | No | No | **Omitida**, sin rastro |
| B, con `%` | Sí | No | **Omitida**, sin rastro |
| C, «percent» y `P = 0.02` | Sí | No | **Omitida**, sin rastro |
| D, «we observed», `%` | Sí | Sí | `primary_finding`, confianza 0,84 |
| E, «we observed», «percent» | No | Sí | `secondary_finding`, confianza 0,68 |
| F, «incidence … was», `%` | Sí | Sí | `primary_finding`, confianza 0,84 |

Las variantes B y C muestran que añadir una métrica reconocible, incluso un valor P, no basta: lo que decide es el verbo.

### Alcance del impacto

- **En el corpus real, desconocido.** No hay ninguna medida de exhaustividad de `heuristic_v1`: los conjuntos de evaluación G2 no tienen etiquetas ([METHODOLOGY.md §4](METHODOLOGY.md#4-evaluación-del-extractor)). No se sabe cuántas frases de los cinco artículos se omiten por esta causa.
- **Afecta a todas las fases posteriores.** Una afirmación omitida no se verifica, no se reproduce y no aparece en los dossiers ni en los recuentos. Los totales (303 afirmaciones) son por tanto un **límite inferior** de las afirmaciones presentes en los textos.
- **También afecta a los análisis subidos** desde «Nuevo análisis», que usan el mismo extractor.

### Estado y decisión

Sin corregir. `heuristic_v1` sigue siendo el extractor predeterminado y no se ha modificado: sus artefactos y los resultados históricos dependen del hash de `src/claim_extractor.py`. No existe un extractor alternativo implementado. Una corrección debería, como mínimo:
1. registrar como candidato rechazado toda frase con señal numérica que no alcance el umbral;
2. reconocer «percent» y las proporciones «k of n» como métricas;
3. medirse frente a etiquetas humanas antes de sustituir al extractor actual.

---

## KF-2. Hash de la Fase 4 no reproducible entre procesos y `AmbiguousRunError` al repetir el pipeline

### Qué ocurre

Se volvió a generar el pipeline completo sobre una copia de `Data/` en un directorio temporal y se comparó con `outputs/`:

| Artefacto | Idénticos a los oficiales |
|---|---|
| Fase 4 (`content_hash`) | 4 de 5 artículos |
| Fase 5 (`content_hash`) | 4 de 5 artículos |
| Fase 6 (por artículo) | 4 de 5 artículos |

El artículo distinto es siempre **Mathys 2019**. Sus afirmaciones son idénticas (127 en `paper.pdf`); solo difiere el campo `warnings` de dos documentos (`paper.pdf` y `supplements/reporting_summary.pdf`).

### Por qué ocurre

Al leer esos PDF, `pypdf` 7.3.1 emite un aviso sobre una fuente CFF Type1 («fontTools is required to fully parse the encoding…»). El texto del aviso incluye la representación de un `IndirectObject`. En `pypdf/generic/_base.py:428` esa representación es:

```python
f"IndirectObject({self.idnum!r}, {self.generation!r}, {id(self.pdf)})"
```

`id(self.pdf)` es una dirección de memoria que cambia en cada proceso. El aviso se guarda dentro del artefacto de la Fase 4, que lleva hash, así que el `content_hash` de Mathys cambia en cada ejecución. El de la Fase 5 cambia también, porque depende del de la Fase 4.

Reproducción, sin escrituras: ejecuta dos veces en procesos distintos y compara el tercer número.

```powershell
.\.venv\Scripts\python.exe -c "import re; from pathlib import Path; from src.document_reader import read_document; d = read_document(Path('Data/AI_Robotix_Hackathon_Papers/05_Mathys_2019_Alzheimers_Single_Cell/paper.pdf')); print(re.findall(r'IndirectObject\(\d+, \d+, \d+\)', ' '.join(d.warnings))[:1])"
```

Salida observada en dos ejecuciones: `IndirectObject(533, 0, 3155872112928)` y `IndirectObject(533, 0, 1955023954208)`.

La comprobación de determinismo de la Fase 6 («2 ejecuciones idénticas») no lo detecta, porque **no vuelve a ejecutar las Fases 4 y 5** (`phase4_phase5_rerun: false` en el índice de ejecución).

### Consecuencia

Si el pipeline completo se ejecuta **dos veces sobre la misma raíz de proyecto**:
1. el nuevo hash de Mathys produce un segundo índice de la Fase 6 vigente;
2. `ResultsRepository.load` y la generación de dossiers fallan con:

```
AmbiguousRunError: More than one current Phase 6 run index: run_index.28ebbaa554ab2d48.json, run_index.370af8a5f36eb720.json
```

Esto se observó en un directorio temporal. Con `outputs/` oficial, el mismo procedimiento impediría arrancar la aplicación.

### Lo que no se ve afectado

- **Los dossiers generados a partir de los artefactos oficiales** con `python -m src.collection_summary` son idénticos byte a byte a los 12 publicados.
- **Los análisis subidos** se ejecutan una sola vez, cada uno en su propia carpeta.

### Estado y medida temporal

Sin corregir. Para evitarlo, ejecuta el pipeline completo una sola vez por raíz de proyecto y regenera en una copia limpia ([README](../README.md#1-generar-los-artefactos)). Una corrección debería eliminar del texto de los avisos los identificadores dependientes del proceso antes de persistirlo, y extender la comprobación de determinismo a las Fases 4 y 5.
