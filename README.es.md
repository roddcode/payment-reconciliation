# payment-reconciliation

**Una notificación de pago no es un pago.**

Una billetera digital avisa "recibiste S/ 25.00". Ese mensaje puede llegar dos veces, llegar tarde,
estar alterado o ser idéntico al pago de otro cliente. `payment-reconciliation` guarda esas
notificaciones como afirmaciones, las compara con un estado de cuenta independiente (CSV) y reporta
lo que la evidencia permite sostener. Cuando no alcanza, lo dice en lugar de adivinar.

Es una herramienta de línea de comandos en Python 3.12, con un webhook autenticado, una base SQLite y
un dashboard local. La conciliación es determinista y nunca llama a un LLM.

[Read in English](README.md) · [Especificación](docs/SPEC.md) ·
[Arquitectura](docs/ARCHITECTURE.md) · [Limitaciones](docs/LIMITATIONS.md) · [Seguridad](SECURITY.md)

![Dashboard local después de la demo: S/ 50.00 corroborados, S/ 40.00 sin evidencia, 99 reintentos sin efecto y S/ 20.00 ambiguos](docs/assets/dashboard.png)

*El dashboard después de la demo. Todos los datos son sintéticos.*

## Inicio rápido

Necesitas Python 3.12+ y [`uv`](https://docs.astral.sh/uv/). El paquete todavía no está en PyPI, así
que se instala desde el repositorio:

```bash
git clone https://github.com/roddcode/payment-reconciliation.git
cd payment-reconciliation
uv sync --locked --python 3.12
uv run payment-reconciliation demo
```

Abre `http://127.0.0.1:8000/`. La demo no necesita configuración ni credenciales. Para ver el
resultado en la terminal sin iniciar un servidor, agrega `--no-serve`.

La demo ejecuta cinco situaciones en las que falla un lector que asume "notificación = venta":

| Situación | Qué llega | Qué reporta |
| --- | --- | --- |
| Tormenta de reintentos | La misma notificación de S/ 25.00, 100 veces a la vez | Un pago y 99 reintentos sin efecto |
| Dos pagos reales, mismo monto | Otros S/ 25.00 con una referencia distinta | Un segundo pago, no un duplicado |
| Notificación sin dinero | S/ 40.00 que no aparecen en el estado de cuenta | `UNMATCHED`, que se muestra como "Uncorroborated" |
| Pagos indistinguibles | Dos notificaciones y dos filas de S/ 10.00, sin referencia | `AGGREGATE_AMBIGUOUS`: S/ 20.00 cuadran, nadie se empareja |
| Entrada inválida | Un formato desconocido y un evento conocido con contenido alterado | Dos excepciones registradas que nunca cuentan como dinero |

## Qué puede responder

Cada resultado pertenece a una de cuatro clases. Ser determinista no lo vuelve certero, así que
"no puedo saberlo" es una respuesta válida.

| Clase | Significado |
| --- | --- |
| `UNAMBIGUOUS_MATCH` | Una notificación y una fila del mismo proveedor comparten referencia única, monto y moneda dentro de la ventana de tiempo admitida |
| `AGGREGATE_AMBIGUOUS` | Los totales cuadran como grupo, pero nada muestra quién pagó cada fila |
| `UNMATCHED` | Falta uno de los lados o compiten varias explicaciones |
| `CONTRADICTORY` | La evidencia se contradice, por ejemplo la misma referencia con otro monto |

Las reglas completas y los códigos de motivo están en la
[especificación](docs/SPEC.md#8-reconciliation-contract).

## Garantías y sus pruebas

| Garantía | Prueba |
| --- | --- |
| 100 entregas HTTP simultáneas de un evento guardan un solo pago | [`test_webhook.py`](tests/test_webhook.py) |
| El mismo evento con otro contenido devuelve `409` y queda registrado | [`test_webhook.py`](tests/test_webhook.py) |
| Importar dos veces el mismo CSV no agrega nada | [`test_csv_import.py`](tests/test_csv_import.py) |
| Los pagos iguales sin referencia nunca se emparejan | [`test_reconciliation.py`](tests/test_reconciliation.py) |
| Conciliar un día conserva una coincidencia que cruza la medianoche | [`test_scoped_reconciliation.py`](tests/test_scoped_reconciliation.py) |
| El dashboard nunca mezcla dos estados de la base | [`test_dashboard_snapshot.py`](tests/test_dashboard_snapshot.py) |
| Fuera de la máquina local, el dashboard exige un token | [`test_dashboard_auth.py`](tests/test_dashboard_auth.py) |

## Úsalo con tus datos

```bash
# 1. Recibe notificaciones. El servidor no arranca sin un token.
export PAYRECON_WEBHOOK_TOKEN="reemplaza-con-un-secreto-fuerte"
uv run payment-reconciliation serve --db payments.sqlite3

# 2. Importa el estado de cuenta
uv run payment-reconciliation import-csv fixtures/statements/v1/may-2026.csv --db payments.sqlite3

# 3. Concilia, opcionalmente por proveedor o rango de fechas
uv run payment-reconciliation reconcile --db payments.sqlite3 --provider yape --date-from 2026-05-01 --date-to 2026-05-31

# 4. Exporta los resultados como JSON o CSV
uv run payment-reconciliation export --db payments.sqlite3 --format json --output outcomes.json
```

En PowerShell, define el token con `$env:PAYRECON_WEBHOOK_TOKEN = "reemplaza-con-un-secreto-fuerte"`.

- La [guía del recolector Android](examples/android-message487/README.md) explica cómo enviar
  notificaciones al webhook.
- Un estado de cuenta pertenece a un proveedor: nómbralo en todas las filas o déjalo vacío en todas.
  Un archivo que mezcla ambas cosas se rechaza.
- `reconcile` con un filtro reemplaza solo los resultados que están completamente adentro. Un
  resultado que cruza el límite queda como estaba, aunque evidencia nueva lo contradiga, y el comando
  te lo avisa. Sin filtros, revisa todos los resultados.
- `demo --db <ruta>` crea un archivo nuevo y se niega a sobrescribir uno existente.

## Cómo funciona

```mermaid
flowchart LR
    N["Notificación de la billetera"] -->|"webhook autenticado"| O["Observación"]
    C["Estado de cuenta"] -->|"importación CSV"| T["Transacción"]
    O --> R["Conciliación determinista"]
    T --> R
    R --> D["Dashboard, JSON y CSV"]
```

Las notificaciones y las filas del estado de cuenta se guardan por separado, y ninguna notificación
puede confirmarse a sí misma. Los montos son céntimos enteros. Las escrituras usan transacciones
`BEGIN IMMEDIATE`, por lo que los reintentos simultáneos esperan su turno. La búsqueda de candidatos
reutiliza una copia incluida de `tieout` 0.1.0; este proyecto decide qué puede demostrar cada
candidato. Más en [Arquitectura](docs/ARCHITECTURE.md).

## Trabajo previo

Ya existen buenas herramientas de conciliación. Si solo necesitas cruzar dos conjuntos de registros,
mira estas primero:

| Proyecto | Licencia | Qué hace |
| --- | --- | --- |
| [`tieout`](https://pypi.org/project/tieout/) 0.1.0 | Apache-2.0 | Cruza registros de bancos, proveedores de pago, libros contables y facturas, y explica cada coincidencia |
| [`reconcile-py`](https://pypi.org/project/reconcile-py/) 0.1.0 | MIT | Conciliación aproximada, determinista y explicable de conjuntos de registros financieros |
| [OpenRecon](https://github.com/Naresh-Paturi-Community/openrecon) | MIT | Cruza transacciones de procesador, pasarela y libro interno, y revisa comisiones y montos |

Este proyecto cubre un paso anterior: recibir notificaciones poco confiables de un teléfono, lograr
que los reintentos no tengan efecto y mantenerlas separadas de la evidencia financiera hasta que un
estado de cuenta las respalde.

## Límites de v0.1

| Área | Estado actual |
| --- | --- |
| Android | Sin probar con un teléfono físico ni con notificaciones reales de Yape |
| Billeteras | Un formato sintético de Yape (`yape/v1`). Plin y los formatos desconocidos se rechazan |
| Moneda | Solo PEN |
| Escala | Una máquina y un archivo SQLite. Sin cuentas ni uso multiempresa |
| Datos | Todos los fixtures, pruebas y demos son sintéticos |

Más detalle en [Limitaciones](docs/LIMITATIONS.md).

## Seguridad y datos guardados

- El token del webhook demuestra quién envió una notificación, no que el dinero haya llegado.
- El dashboard está abierto cuando el servidor escucha solo en tu propia máquina, que es lo normal. En
  cualquier otra dirección exige el mismo token, que un navegador no puede enviar por sí solo. Para
  verlo desde otra computadora, conserva la dirección predeterminada y conéctate por un túnel SSH.
- No se guardan el texto de la notificación, los nombres de remitentes ni las referencias en claro.
  Las referencias se guardan como SHA-256 sin sal, lo que **no** vuelve anónima una referencia corta:
  se puede adivinar probando todos los valores. Los identificadores de evento y los nombres de los
  CSV se guardan tal como llegan.

Lee [SECURITY.md](SECURITY.md) antes de exponer el servidor a una red.

## Cómo verificarlo

```bash
uv run ruff check .
uv run mypy src tests
uv run pytest
uv run python benchmarks/bench_reconciliation.py
```

Las pruebas corren sin red y sin credenciales. El benchmark concilia 1,250 registros sintéticos (650
notificaciones y 600 filas) y debe producir 500 coincidencias, 50 grupos ambiguos y 50 resultados sin
respaldo. Imprime el tiempo transcurrido, que depende de tu máquina.

## Licencia

[Apache-2.0](LICENSE). El código reutilizado, sus versiones y licencias están en
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
