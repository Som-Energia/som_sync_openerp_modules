# Conciliació trimestral ERP – Odoo (`only_moves`)

Compara per compte de destinació el nombre d'apunts amb import, el deure,
l'haver i el saldo. Executa les extraccions després de completar la cua de
sincronització, sense canvis comptables entre les dues lectures.

## Exportació i comparació

Des de `scripts/reconciliation/`, amb Bash i Python 3.8+ amb `psycopg2`.
L'exportador llegeix `scripts/dbconfig.py` local amb Python 3. Defineix-hi
`psycopg` (ERP) i `psycopg_odoo` (Odoo) com a diccionaris de connexió amb
`database`, `host`, `port`, `user` i `password`. Mantén el fitxer fora de Git.

Configura els identificadors de les companyies. Comprova'ls amb
`SELECT id, name FROM res_company;` a cada sistema. A Odoo selecciona la
companyia d'assentaments, no la d'`all_in`.

Exemple amb identificadors de companyia que cal adaptar:

```bash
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
`OK`, `DIFFERENCES` o `ERROR`. Els errors de connexió ometen les dades sensibles.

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

## Com interpretar `differences.csv`

Cada fila correspon a **un compte amb discrepàncies**, no a un assentament.
Totes les diferències es calculen com a **ERP − Odoo**. Per exemple,
`delta_lines = -1` vol dir que Odoo té un apunt més que l'ERP en aquest compte.
Un mateix assentament pot afectar diverses files del CSV.

### Columnes i signes

| Columna | Què mesura | Si és positiva | Si és negativa |
|---|---|---|---|
| `account_code` | Codi del compte després del mapeig | — | — |
| `status` | Tipus de discrepància | — | — |
| `delta_lines` | Diferència en el nombre d'apunts amb import | Més apunts a l'ERP | Més apunts a Odoo |
| `delta_debit` | Diferència del deure acumulat | Més deure a l'ERP | Més deure a Odoo |
| `delta_credit` | Diferència de l'haver acumulat | Més haver a l'ERP | Més haver a Odoo |
| `delta_balance` | `delta_debit − delta_credit` | Saldo superior a l'ERP | Saldo superior a Odoo |

**El signe del saldo no indica on falten apunts.** Un haver més alt a l'ERP
fa que `delta_balance` sigui negatiu si el deure coincideix. Comença pel
recompte i mira després el deure i l'haver per separat.

### Valors de `status`

| Valor | Significat |
|---|---|
| `mismatch` | El compte apareix a les dues extraccions, però difereix almenys un indicador. |
| `only_erp` | El compte només apareix a l'extracció de l'ERP. |
| `only_odoo` | El compte només apareix a l'extracció d'Odoo. |

Si un compte no apareix en una extracció, el comparador pren els seus valors
com a zero. Això no implica que el compte no existeixi al pla comptable:
pot ser que no tingui moviments amb import dins del període seleccionat.

### Exemples del segon trimestre de 2026

**Tres apunts més a l'ERP per compte.** Els signes dels saldos són oposats,
però els dos recomptes són positius:

```csv
account_code,status,delta_lines,delta_debit,delta_credit,delta_balance
400000100,mismatch,3,56.32,0.00,56.32
555000008,mismatch,3,0.00,56.32,-56.32
```

L'ERP té 56,32 € més al deure de `400000100` i el mateix import de més
a l'haver de `555000008`. Això és compatible amb tres assentaments de dos
apunts pendents de sincronitzar. Cal verificar els identificadors a Odoo:
un vincle absent a l'ERP no demostra que falti l'assentament a Odoo.

**Un apunt més a Odoo per compte.** Aquí els dos recomptes són negatius:

```csv
account_code,status,delta_lines,delta_debit,delta_credit,delta_balance
410900000,mismatch,-1,-3708.06,0.00,-3708.06
600000008,mismatch,-1,0.00,-3708.06,3708.06
```

Odoo té 3.708,06 € més al deure del primer compte i a l'haver del segon.
En aquest cas, el mateix assentament estava en esborrany a l'ERP (`draft`)
i comptabilitzat a Odoo (`posted`). Només l'extracció d'Odoo l'incloïa.

### Altres casos possibles

| Exemple | Interpretació |
|---|---|
| `delta_lines = 2` i els tres imports a zero | L'ERP té dos apunts més, però els totals coincideixen. Revisa si s'han agrupat o desglossat imports. |
| `delta_lines = 0`, `delta_debit = 100.00` i `delta_credit = 0.00` | Hi ha tants apunts a l'ERP com a Odoo, però l'ERP té 100 € més al deure. Revisa els imports i el mapeig. |
| `delta_debit = 100.00` i `delta_credit = 100.00` | El saldo coincideix, però l'ERP té 100 € més tant al deure com a l'haver. |

### Com investigar una diferència

1. Busca imports que es compensin entre comptes i compara els recomptes.
2. Localitza els assentaments candidats als dos sistemes. Contrasta `account_move.id`
   de l'ERP amb `account_move.pnt_erp_id` a Odoo dins la companyia correcta.
3. Comprova l'estat, les dates, els imports i els comptes abans de repetir
   una sincronització. Revisa també els controls següents.
4. Després de resoldre la incidència, repeteix la conciliació del mateix trimestre.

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
Proves amb configuració fictícia i controlador simulat: `bash test_run_reconciliation.sh`.
