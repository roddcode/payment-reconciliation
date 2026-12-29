# payment-reconciliation

**Una notificación de pago no es un pago.**

`payment-reconciliation` es un motor determinista en Python orientado a evidencia para ingerir
notificaciones de billeteras digitales, corroborarlas contra estados de cuenta CSV independientes
y reportar resultados explícitos de conciliación usando **SQLite WAL**, **cero LLMs en tiempo
de ejecución (`$0.00` en inferencia)** y **sin adivinar ante ambigüedad**.

> [Read in English (README.md)](README.md) · [Especificación pública](docs/SPEC.md) ·
> [Arquitectura](docs/ARCHITECTURE.md) · [Limitaciones](docs/LIMITATIONS.md)

## Por qué existe

La mayoría de lectores de notificaciones tratan un aviso de Android como un pago confirmado. En
operación real, las notificaciones se reintentan, se duplican, se retrasan, se mutan o llegan con
montos idénticos (`S/ 10.00` + `S/ 10.00`) sin una referencia que los distinga.

Este proyecto aplica cuatro garantías estrictas:

1. **Fuentes de evidencia independientes:** Una observación de notificación nunca confirma fondos
   por sí sola; corroborar requiere un CSV financiero importado de forma independiente.
2. **Idempotencia transaccional en ambos canales:** Los reintentos del webhook se serializan con
   `BEGIN IMMEDIATE` en SQLite (100 entregas concurrentes idénticas → 1 observación + 99 reintentos
   sin efecto; payload mutado con el mismo `event_id` → `409 Conflict`). Reimportar el mismo CSV
   es un no-op.
3. **Cuatro resultados explícitos (*determinismo ≠ certeza*):**
   - `UNAMBIGUOUS_MATCH`: coincidencia 1:1 exacta respaldada por una referencia mutua única.
   - `AGGREGATE_AMBIGUOUS`: los totales cuadran como un conjunto (ej. dos observaciones de
     `S/ 10.00` contra dos filas CSV de `S/ 10.00` sin referencia), pero nunca se emparejan
     arbitrariamente.
   - `UNMATCHED` (`UNCORROBORATED` / `UNMATCHED`): sin respaldo financiero, sin notificación,
     fuera de ventana, proveedor desconocido o subconjuntos en competencia (`SUBSET_EXHAUSTED`).
   - `CONTRADICTORY` (`REJECTED` / `409 Conflict`): monto o moneda contradictoria bajo una misma
     referencia, formato de proveedor desconocido, payload inválido o conflicto de `event_id`.
4. **Cero PII almacenada y aritmética exacta:** Unidades menores enteras (`Decimal` en fronteras,
   nunca `float`), sin guardar ni loguear texto de notificaciones ni códigos de seguridad, y `0`
   llamadas LLM.

## Inicio rápido (demo en 1 comando)

Requiere Python 3.12+ y [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/roddcode/payment-reconciliation.git
cd payment-reconciliation
uv sync --locked --python 3.12
uv run payment-reconciliation demo
```

Esto ejecuta los **5 escenarios adversariales sintéticos** contra la base SQLite WAL real y sirve
el dashboard HTML en vivo en `http://127.0.0.1:8000/`:

| Escenario | Entrada | Resultado garantizado |
| --- | --- | --- |
| 1. Replay masivo concurrente | 100 entregas concurrentes de Pago A (`S/ 25.00`, `OP-DEMO-0001`) | 1 aceptada, 99 reintentos sin efecto → `UNAMBIGUOUS_MATCH` |
| 2. Colisión legítima | Pago B independiente (`S/ 25.00`, `OP-DEMO-0002`) | Preservado como 2.º `UNAMBIGUOUS_MATCH` (`S/ 50.00` corroborados) |
| 3. Observación sin respaldo | Evento C (`S/ 40.00`, ausente del CSV) | `UNCORROBORATED` (`NO_FINANCIAL_BACKING`) |
| 4. Cohorte ambigua 2×2 | Dos obs de `S/ 10.00` vs. dos filas CSV de `S/ 10.00` (sin ref) | `AGGREGATE_AMBIGUOUS` (`S/ 20.00`, sin asignación individual) |
| 5. Formato desconocido y conflicto | Emisor desconocido + reintento mutado de Pago A (`409`) | Registrados como excepciones `origin='ingestion'`, nunca contados como dinero |

Para ejecutar la demo sin levantar el servidor HTTP:

```bash
uv run payment-reconciliation demo --no-serve
```

`demo --db <ruta>` crea una base nueva y rechaza una ruta existente con código de salida `2`;
omití `--db` para usar una base temporal nueva.

## Comandos de la CLI

```bash
# 1. Levantar webhook autenticado + dashboard en vivo (falla cerrado si falta el token)
export PAYRECON_WEBHOOK_TOKEN="reemplaza-con-un-secreto-largo"
uv run payment-reconciliation serve --db payments.sqlite3 --host 127.0.0.1 --port 8000

# 2. Importar un estado de cuenta CSV independiente (atómico e idempotente)
uv run payment-reconciliation import-csv fixtures/statements/v1/may-2026.csv --db payments.sqlite3

# 3. Ejecutar conciliación determinista (opcionalmente acotada por proveedor o fechas)
uv run payment-reconciliation reconcile --db payments.sqlite3 --provider yape --date-from 2026-05-01 --date-to 2026-05-31

# 4. Exportar resultados y contadores en JSON o CSV (cero PII)
uv run payment-reconciliation export --db payments.sqlite3 --format json --output outcomes.json
```

> **Conciliación acotada:** `reconcile --provider` o `--date-from`/`--date-to` reemplaza solo los
> resultados de conciliación cuyos miembros caen dentro del filtro. Si un resultado existente
> tiene miembros dentro y fuera del filtro (por ejemplo una coincidencia que cruza la medianoche),
> el resultado completo se conserva intacto y sus miembros dentro del filtro no se recalculan; los
> demás miembros dentro del filtro sí se recalculan.

> **Validación de entrada:** `reconcile` rechaza `--date-from` posterior a `--date-to` con código
> de salida `2` antes de abrir SQLite; fechas iguales son válidas. `import-csv` exige un único
> alcance de proveedor por estado de cuenta: o todas las filas están vacías (alcance desconocido)
> o todas nombran al mismo proveedor. Mezclar celdas de proveedor vacías y con nombre rechaza el
> archivo completo.

> **Nota de seguridad:** `PAYRECON_WEBHOOK_TOKEN` (`Authorization: Bearer <token>`) demuestra un
> **emisor autorizado**, nunca fondos liquidados. Consulta la guía de integración en
> [`examples/android-message487/README.md`](examples/android-message487/README.md).

## Verificación y benchmark reproducible

```bash
uv run ruff check .
uv run mypy src tests
uv run pytest
uv run python benchmarks/bench_reconciliation.py
```

### Metodología y entorno del benchmark

[`benchmarks/bench_reconciliation.py`](benchmarks/bench_reconciliation.py) genera una carga
sintética fija de **1.250 registros** (**650 observaciones** + **600 filas de estado de cuenta**:
500 pares 1:1 con referencia repartidos en 30 días, 50 cohortes ambiguas 2×2 sin referencia y 50
observaciones sin respaldo) y mide `reconcile_evidence(...)` con `time.perf_counter()`.

Ejecución local verificada (Windows 11, Python 3.12.13, entorno `uv` bloqueado):

- **Registros totales:** 1.250 (650 observaciones, 600 transacciones)
- **Resultados:** 600 (`500 UNAMBIGUOUS_MATCH`, `50 AGGREGATE_AMBIGUOUS`, `50 UNMATCHED`, `0 CONTRADICTORY`)
- **Tiempo medido:** `98.91 ms`
- **Inferencias LLM:** `0` (`$0.00`)

## Estado y atribución

- **Alcance v0.1:** Solo gramática sintética `yape/v1`; ningún formato Plin registrado; **la
  validación física con un dispositivo Android real y notificaciones reales de Yape sigue
  pendiente** (ver [`docs/LIMITATIONS.md`](docs/LIMITATIONS.md)).
- **Licencia:** Apache-2.0 ([`LICENSE`](LICENSE)).
- **Procedencia de terceros:** Versiones exactas, licencias y cambios locales de cada componente
  reutilizado (incluido `tieout 0.1.0` vendored bajo Apache-2.0 en
  `src/payment_reconciliation/_tieout/`) en [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
