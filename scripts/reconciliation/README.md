# Conciliació trimestral ERP – Odoo (`only_moves`)

Compara per compte de destinació el nombre d'apunts amb import, el deure,
l'haver i el saldo. Executa les extraccions després de completar la cua de
sincronització, sense canvis comptables entre les dues lectures.

## Exportació i comparació

Des de `scripts/reconciliation/`, amb Bash, `psql` 12 o superior i Python 3.8+.
Configura `ERP_DB` i `ODOO_DB` amb les connexions de lectura i `ERP_COMPANY`
i `ODOO_COMPANY` amb els identificadors de les companyies. Comprova'ls amb
`SELECT id, name FROM res_company;` a cada sistema. A Odoo selecciona la
companyia d'assentaments, no la d'`all_in`.

Exemple amb connexions fictícies. Adapta els valors i utilitza `~/.pgpass`
o introdueix les contrasenyes quan les demani `psql`.

```bash
export ERP_DB="host=localhost port=5433 dbname=somenergia user=readonly"
export ODOO_DB="host=localhost port=5434 dbname=odoo180 user=readonly"
export ERP_COMPANY=1
export ODOO_COMPANY=45

./run_reconciliation.sh 2026 Q2
```

Indica l'any i el trimestre (`Q1` a `Q4`). La data final és **exclusiva**:
per a `2026 Q2` es processen els apunts des de l'1 d'abril fins al 30 de juny.
Cada execució mostra el directori nou `~/reconciliation/2026_Q2/run.XXXXXXXX/`
amb `erp_account_balances.csv`, `odoo_account_balances.csv` i `differences.csv`.

El terminal i `reconciliation.log` mostren l'inici i el final, el pas actual,
les files exportades, la durada de cada pas i el total. Durant cada consulta
hi ha un avís cada 30 segons amb el temps transcorregut. El resum indica
`OK`, `DIFFERENCES` o `ERROR`. Els errors detallats de `psql` surten al terminal.

`differences.csv` només conté les incidències. Les diferències són **ERP − Odoo**,
amb imports decimals exactes. Un compte absent es tracta com a zero per al càlcul
i es marca com a `only_erp` o `only_odoo`. `mismatch` indica que almenys una
magnitud difereix, encara que el saldo coincideixi.

| Codi de sortida | Significat |
|---|---|
| 0 | Coincidència agregada; el CSV només té la capçalera. |
| 1 | Hi ha diferències. Revisa els comptes indicats. |
| 2 | Configuració o exportació fallida, entrada buida o invàlida. Descarta els CSV parcials. |

Els dos sistemes filtren per data de l'apunt i exclouen els apunts amb deure
i haver zero. L'ERP agrupa els comptes que comparteixen `odoo_account_code`;
si falta, mostra el codi original. Revisa especialment els codis de 12 dígits
sense mapeig. Odoo inclou els assentaments manuals per detectar imports addicionals.
L'obertura s'inclou si la data cau dins del rang. No s'afegeixen saldos anteriors.

## Controls abans de tancar el trimestre

El cron selecciona per data de l'assentament i exigeix que **tots** els apunts
siguin vàlids. L'exportació ERP filtra cada apunt individualment. Per incloure
els dos controls en la mateixa execució, afegeix `--checks`:

```bash
./run_reconciliation.sh 2026 Q2 --checks
```

Revisa `erp_date_mismatches.csv` i `erp_invalid_move_lines.csv` encara que la
comparació retorni 0: les files dels controls no alteren el resultat agregat.
Identifica les files que travessen el límit del trimestre i els assentaments amb
apunts no vàlids, fins i tot si aquests tenen import zero. Aquests controls
poden recórrer l'històric si `account_move.date` no està indexat.

La coincidència agregada no demostra identitat apunt per apunt. Davant d'una
diferència, contrasta `account_move_line.id` de l'ERP amb `pnt_erp_id` a Odoo
dins la companyia corresponent. Conserva els CSV, les dates i les companyies
amb l'informe comptable del mateix moment.

Proves del comparador: `python3 -m unittest test_compare_account_balances`.
Proves de l'execució trimestral amb `psql` simulat: `bash test_run_reconciliation.sh`.
