# Caso de fallo documentado

Este documento describe un caso real en el que DOMINGRIX AI se equivoca, por qué ocurre y cómo comprobarlo. Todo lo que aparece aquí se ha reproducido con el código actual (comprobación más reciente: 2026-12-10). Las reproducciones solo escriben en carpetas temporales.

| ID | Componente | Qué falla | Estado |
|---|---|---|---|
| **KF-1** | Extracción de afirmaciones (`heuristic_v1`) | Omite sin dejar rastro una afirmación cuantitativa explícita | **Abierto.** Es el fallo documentado principal |
| KF-2 | Lectura de PDF | El hash de un artefacto puede variar entre ejecuciones; repetir el pipeline en la misma carpeta bloqueaba la carga | Abierto, pero ya **no afecta** al uso normal (§2) |

Al final se resumen tres fallos que aparecieron en las pruebas de cierre y que **ya están corregidos** (§3).

---

## 1. KF-1: una afirmación cuantitativa se omite sin dejar rastro

### Qué ocurre

Un artículo contiene en su sección de resultados esta frase:

> In cohort 01 the rate was 1.1 percent among 11 of 90 cases.

Es una afirmación cuantitativa explícita: una tasa, con su numerador y su denominador. El sistema lee bien el PDF y detecta la sección de resultados, pero **no extrae la afirmación**. Además, no la registra como candidato rechazado ni emite ninguna advertencia:

```
reader_status = ok
claims = 0 · rejected_candidates = 0 · warnings = 0
```

La consecuencia es que el error queda **invisible** para todo lo que viene después: la afirmación no se verifica, no se recalcula, no aparece en el dossier y no cuenta en los totales.

### Por qué ocurre

El extractor decide si una frase de resultados es un hallazgo con reglas léxicas (`src/claim_extractor.py`):

1. `_evaluate_prose_sentence` solo puntúa una frase de resultados como hallazgo si contiene un **verbo de hallazgo empírico** de una lista cerrada, `_EMPIRICAL_FINDING_PATTERNS`. Esa lista incluye formas como «observed», «was associated with» o «incidence … was». Que la frase contenga cifras no basta, salvo en pies de figura o de tabla.
2. «the rate was …» no coincide con ningún patrón. Ninguna categoría alcanza el umbral de 0,45 y la función devuelve `None`.
3. Esa salida **no se registra** como candidato rechazado ni como advertencia. Por eso la omisión no deja rastro.

Hay un factor secundario: la expresión de métricas (`_METRIC_EXPRESSION_RE`) reconoce los porcentajes solo con el símbolo `%`, así que «1.1 percent» no cuenta como métrica. Esto no causa la omisión por sí solo (la variante B lo demuestra), pero baja la categoría asignada cuando sí hay un verbo empírico (variante E).

### Cómo reproducirlo

Desde la raíz del repositorio, con el entorno instalado. El script crea un PDF de una página en una carpeta temporal para cada variante de la frase:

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

Resultado obtenido:

| Variante | ¿Métrica reconocida? | ¿Verbo de hallazgo? | Resultado |
|---|---|---|---|
| A: frase original («percent») | No | No | **Omitida**, sin rastro |
| B: con `%` | Sí | No | **Omitida**, sin rastro |
| C: «percent» y `P = 0.02` | Sí | No | **Omitida**, sin rastro |
| D: «we observed» y `%` | Sí | Sí | `primary_finding`, confianza 0,84 |
| E: «we observed» y «percent» | No | Sí | `secondary_finding`, confianza 0,68 |
| F: «incidence … was» y `%` | Sí | Sí | `primary_finding`, confianza 0,84 |

Las variantes B y C muestran que añadir una métrica reconocible, incluso un valor P, no basta: lo que decide es el verbo.

### Impacto

- **En el corpus real, desconocido.** La exhaustividad del extractor no se ha medido frente a una revisión humana, así que no se sabe cuántas frases de los artículos se omiten por esta causa. Las 303 afirmaciones de la colección inicial son, por tanto, un **límite inferior** de las que contienen los textos.
- **Afecta a todo lo que viene después de la extracción:** verificación, reproducibilidad, dossiers y recuentos.
- **Afecta igual a cualquier artículo nuevo**, sea de la línea de comandos o de «Nuevo análisis».
- **Es más probable en textos que no están en inglés**, porque los patrones son léxicos y en inglés. Un documento en español de 6 páginas y 16.923 caracteres produjo 0 afirmaciones. La aplicación lo muestra con un aviso explícito: «No se extrajeron afirmaciones con el extractor actual. Esto no significa que el documento carezca de información científica…».

### Por qué no se ha corregido

`heuristic_v1` es el extractor predeterminado, y los resultados oficiales de la colección dependen del hash exacto de su código. Si se cambia una sola línea, esos resultados quedan marcados como obsoletos y deben regenerarse.

Una corrección debería, como mínimo:
1. registrar como candidato rechazado toda frase con señal numérica que no alcance el umbral, para que la omisión sea visible;
2. reconocer «percent» y las proporciones «k of n» como métricas;
3. medirse frente a una revisión humana antes de sustituir al extractor actual.

---

## 2. KF-2: hash no reproducible entre procesos

### Qué ocurre

Al regenerar la colección completa en una carpeta nueva, los artefactos de 4 de los 5 artículos son idénticos byte a byte a los oficiales. El de **Mathys 2019** difiere. Sus afirmaciones son idénticas: solo cambia el texto de una advertencia del lector de PDF.

### Por qué ocurre

Al leer dos de sus PDF, la biblioteca `pypdf` 7.3.1 emite una advertencia sobre una fuente tipográfica. Ese texto incluye `IndirectObject(533, 0, <número>)`, donde el tercer número es una **dirección de memoria del proceso** (`id(self.pdf)`). La advertencia se guarda dentro del artefacto, que lleva hash, así que el hash cambia en cada ejecución.

Reproducción sin escrituras: ejecuta el comando dos veces y compara el tercer número.

```powershell
.\.venv\Scripts\python.exe -c "import re; from pathlib import Path; from src.document_reader import read_document; d = read_document(Path('Data/AI_Robotix_Hackathon_Papers/05_Mathys_2019_Alzheimers_Single_Cell/paper.pdf')); print(re.findall(r'IndirectObject\(\d+, \d+, \d+\)', ' '.join(d.warnings))[:1])"
```

### Consecuencia y mitigación actual

Si el pipeline se ejecuta **dos veces sobre la misma carpeta de proyecto**, aparece una segunda ejecución vigente. Los resultados se niegan entonces a cargarse (`AmbiguousRunError`) para no mezclar resultados.

Ya no afecta al uso normal:
- `python -m src.run_review` crea **siempre una carpeta de ejecución nueva**, así que repetir la revisión nunca choca con una anterior.
- Si alguien abre una carpeta con dos ejecuciones vigentes, la aplicación se detiene con un mensaje que explica la causa y cómo resolverla, en lugar de mostrar resultados dudosos.

Una corrección definitiva eliminaría los identificadores que dependen del proceso antes de guardar las advertencias. No se ha aplicado porque modifica la lectura de documentos, de la que dependen los hashes de los resultados oficiales.

---

## 3. Fallos encontrados en las pruebas de cierre y ya corregidos

Se probaron carpetas con formas distintas de la colección inicial, como las que podría aportar un evaluador:

| Caso probado | Fallo observado | Corrección |
|---|---|---|
| Carpeta de artículo con espacios o acentos («Pérez et al 2021 – Estudio») | La ejecución completa se detenía (`ArtifactPathSecurityError`) y no se generaba ningún dossier | `run_review` convierte esos nombres en identificadores seguros, sin espacios ni acentos, e informa del cambio |
| Un PDF dañado junto a un artículo correcto | No se generaba el dossier del artículo dañado ni el resumen de la colección, y la ejecución se mostraba como completada | El PDF ilegible ya no bloquea el dossier. Si algún dossier falla, se informa explícitamente en la consola y en la aplicación |
| Artículos sin prefijo numérico («Smith_2020») | El título perdía la primera palabra («2020») | Ahora solo se elimina un prefijo de índice («01_», «U01_») |

Cada caso tiene su prueba automática en `tests/test_run_review.py`.
