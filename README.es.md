<h1 align="center">payment-reconciliation</h1>

<p align="center"><b>Una notificación de pago no es un pago.</b></p>

<p align="center">
  <a href="https://github.com/roddcode/payment-reconciliation/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/roddcode/payment-reconciliation/ci.yml?branch=main&style=for-the-badge&labelColor=1B2A30&color=0F6B4F&label=CI" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12+-0F6B4F?style=for-the-badge&labelColor=1B2A30" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0F6B4F?style=for-the-badge&labelColor=1B2A30" alt="Licencia Apache-2.0"></a>
</p>

<p align="center">
  <a href="#inicio-rápido">Inicio rápido</a> ·
  <a href="#garantías-y-sus-pruebas">Garantías</a> ·
  <a href="#cómo-funciona">Cómo funciona</a> ·
  <a href="#límites-de-v01">Límites</a> ·
  <a href="docs/SPEC.md">Especificación</a>
</p>

<p align="center"><a href="README.md">English</a> · Español</p>

Una billetera digital avisa "recibiste S/ 25.00". Ese mensaje puede llegar dos veces, llegar tarde,
estar alterado o ser idéntico al pago de otro cliente. `payment-reconciliation` lo trata como una
afirmación, lo compara con un estado de cuenta independiente y reporta solo lo que la evidencia
permite sostener.

Al cerrar caja, permite responder dos preguntas: **¿Qué avisos tienen respaldo en el extracto?
¿Cuáles requieren revisión?** No autoriza ventas, no identifica pedidos ni mueve dinero. Si llegan
dos avisos iguales y el extracto muestra un solo ingreso, verifica el cobro en la billetera antes
de entregar el producto.

La demo muestra la diferencia. Envía **106 notificaciones que suman S/ 2,783.00**, contra un estado de
cuenta que tiene S/ 70.00. El resultado:

| Monto | Qué permite sostener la evidencia |
| --- | --- |
| **S/ 50.00** | Demostrado: dos pagos, cada uno unido a su propia fila |
| **S/ 20.00** | El dinero está, pero nada muestra quién pagó cada fila |
| **S/ 40.00** | Notificado, sin un ingreso correspondiente en este extracto |

![Dashboard local después de la demo: S/ 50.00 corroborados, S/ 40.00 sin evidencia, 99 reintentos sin efecto y S/ 20.00 ambiguos](docs/assets/dashboard.png)

*El dashboard local después de la demo. Todos los datos son sintéticos.*

Es una herramienta de línea de comandos en Python, con un webhook autenticado, una base SQLite y un
dashboard local. La conciliación es determinista y nunca llama a un LLM.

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

La demo cubre cinco situaciones en las que falla la idea de "notificación = venta":

| Situación | Qué llega | Qué reporta |
| --- | --- | --- |
| Tormenta de reintentos | La misma notificación de S/ 25.00, entregada 100 veces en paralelo | Un pago y 99 reintentos sin efecto |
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
| En mundos simulados con referencias únicas, ningún aviso queda unido a otro pago | [`test_evidence_simulator.py`](tests/test_evidence_simulator.py) |
| Fuera de la máquina local, el dashboard exige un token | [`test_dashboard_auth.py`](tests/test_dashboard_auth.py) |

## ¿Cuántas veces se confirma el pago equivocado?

El repositorio incluye un simulador que sabe qué pagos ocurrieron de verdad. Pierde, repite y demora
notificaciones, quita filas del extracto y referencias, y después compara cada confirmación con la
verdad. Todos los métodos reciben la misma evidencia.

Escenario difícil, con 4,000 pagos simulados en una tienda pequeña que solo usa ocho precios:

| Forma de emparejar | Correctos | Pago equivocado confirmado | Sin confirmar |
|---|---:|---:|---:|
| Monto y fecha | 1,611 | 1,725 | 1,641 |
| Primero la referencia, luego monto y fecha | 2,493 | 861 | 759 |
| `payment-reconciliation` | 1,391 | 0 | 1,861 |

El costo está a la vista: este proyecto deja más pagos para que los revise una persona. "Sin confirmar"
cuenta solo los pagos que tenían notificación y fila en el extracto. Las tasas de fallo son
[supuestos elegidos para exigir a los métodos](benchmarks/evidence_simulator.py), así que la tabla sirve
para comparar y no para predecir lo que pasaría en una tienda real. El cero tampoco es una garantía:
si el banco repite una referencia y se pierde la evidencia que lo mostraría, el proyecto puede
equivocarse, como ocurrió dos veces en el tercer escenario. Consulta las
[limitaciones](docs/LIMITATIONS.md).

### Cuando el mensaje no trae referencia

Otros proyectos públicos reportan que los mensajes reales de Yape y Plin no traen número de operación.
En la misma tienda, sin referencias y con la hora en cada fila del extracto:

| Forma de emparejar | Correctos | Pago equivocado confirmado | Sin confirmar |
|---|---:|---:|---:|
| Monto y fecha | 2,208 | 1,128 | 1,044 |
| Único candidato por monto y hora | 2,346 | 16 | 906 |
| `payment-reconciliation` | 0 | 0 | 3,252 |

La tercera fila tiene cero errores porque el motor no confirma nada sin referencia.
La segunda acepta una pareja única por monto y hora. De sus 16 confirmaciones equivocadas,
12 corresponden a pagos ausentes del extracto.

### ¿Qué revisaría una persona?

Después de conciliar, `review-candidates` solo muestra grupos ambiguos con un aviso y una fila con
hora, ambos sin referencia y sin otra opción en 15 minutos. Las sugerencias no cambian el total
confirmado.

Dos clientes pagan S/ 25.00 con un minuto de diferencia. El primer pago no figura en el extracto
y el segundo aviso nunca llega. Quedan un aviso y una fila que parecen encajar, pero pertenecen
a pagos distintos. [Prueba este caso](tests/test_evidence_simulator.py):

```bash
uv run pytest -q tests/test_evidence_simulator.py -k review_queue
```

En el escenario sin referencias, **639 de 645 sugerencias** unieron datos del mismo pago
(99.07% de precisión). Seis fueron incorrectas. En cuatro de esas seis, el pago notificado no figuraba
en el extracto. Los otros tres escenarios no generaron sugerencias. Esta cifra mide las parejas
sugeridas, no la cobertura de los 4,000 pagos ni las decisiones de una tienda. Reproduce los cuatro escenarios:

```bash
uv run python benchmarks/evidence_simulator.py
```

## Úsalo con tus datos

```bash
# 1. Recibe notificaciones. El servidor no arranca sin un token.
export PAYRECON_WEBHOOK_TOKEN="reemplaza-con-un-secreto-fuerte"
uv run payment-reconciliation serve --db payments.sqlite3

# 2. Importa el estado de cuenta
uv run payment-reconciliation import-csv fixtures/statements/v1/may-2026.csv --db payments.sqlite3

# O importa la hoja de cálculo que Yape te envía por correo
uv run payment-reconciliation import-yape-report ReporteTransacciones.xlsx --db payments.sqlite3

# 3. Concilia, opcionalmente por proveedor o rango de fechas
uv run payment-reconciliation reconcile --db payments.sqlite3 --provider yape --date-from 2026-05-01 --date-to 2026-05-31

# Consulta los candidatos para revisar por separado (opcional)
uv run payment-reconciliation review-candidates --db payments.sqlite3

# 4. Exporta los resultados como JSON o CSV
uv run payment-reconciliation export --db payments.sqlite3 --format json --output outcomes.json
```

En PowerShell, define el token con `$env:PAYRECON_WEBHOOK_TOKEN = "reemplaza-con-un-secreto-fuerte"`.

- La [guía del recolector Android](examples/android-message487/README.md) explica cómo enviar
  notificaciones al webhook.
- Un estado de cuenta pertenece a un proveedor: nómbralo en todas las filas o déjalo vacío en todas.
  Un archivo que mezcla ambas cosas se rechaza.
- Límites de Excel: 4 MiB en disco, 16 MiB descomprimidos declarados, 256 entradas ZIP y 10,000 filas por 64 columnas en la primera hoja.
- `import-yape-report` conserva solo los pagos que recibiste. No guarda nombres, mensajes ni tu número
  de teléfono. Reimportar el mismo reporte convertido no suma nada. Si otro reporte repite monto
  y segundo, `yape_report_overlap` rechaza el archivo entero. Revisa la fila indicada y pide un
  período sin superposición. La coincidencia no prueba que sea el mismo pago.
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
`BEGIN IMMEDIATE`, por lo que los reintentos simultáneos esperan su turno. Más en
[Arquitectura](docs/ARCHITECTURE.md).

La aritmética viene de [`tieout`](https://pypi.org/project/tieout/) 0.1.0, copiado en el repositorio
con su licencia y cada cambio local registrado. Sus coincidencias son solo candidatos. `tieout`
desempata algunos casos por fecha, algo razonable para libros contables pero no como prueba de un
pago, así que este proyecto decide qué puede demostrar cada candidato.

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

Queda pendiente la [validación en un teléfono físico](docs/SPEC.md#next-step). Guarda una copia de la
base antes de actualizar: al iniciar se agrega una columna de origen que admite valores nulos.
[No mezcles CSV y reportes de Yape para los mismos pagos](docs/LIMITATIONS.md).

| Área | Estado actual |
| --- | --- |
| Android | Probado desde un [emulador con Android 15](examples/android-message487/README.md#run-the-whole-path-on-an-emulator) y mensajes sintéticos, no con un teléfono físico ni con notificaciones reales de Yape. Android 15 puede ocultar textos que contienen códigos |
| Billeteras | Tres formatos de mensaje: uno sintético (`yape/v1`), y los de Yape y Plin (BBVA) que reportan otros proyectos. Los reportados no traen referencia y no los verificamos en un teléfono |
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

Las pruebas corren sin red y sin credenciales. Una de ellas genera conjuntos de montos al azar, cuenta
por fuerza bruta de cuántas formas cuadran y falla si el motor llama ambiguo a un conjunto con más de
una explicación posible. El benchmark concilia 1,250 registros sintéticos (650
notificaciones y 600 filas) y debe producir 500 coincidencias, 50 grupos ambiguos y 50 resultados sin
respaldo. Imprime el tiempo transcurrido, que depende de tu máquina.

El [simulador de evidencia](https://github.com/roddcode/payment-reconciliation/pull/1) también hubo que
probarlo, porque su primera versión pasaba con un error conocido en el motor:
[Mi simulador estaba en verde y no probaba nada](https://www.roddcode.com/writing/my-simulator-was-green-and-proved-nothing).

## Licencia

[Apache-2.0](LICENSE). El código reutilizado, sus versiones y licencias están en
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
