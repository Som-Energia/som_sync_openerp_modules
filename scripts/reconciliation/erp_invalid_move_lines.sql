-- A single invalid line, even with zero amounts, blocks the entire move.
SELECT am.id AS move_id, aml.id AS line_id, am.date AS move_date,
       aml.state AS line_state, aa.code, aa.odoo_account_code, aml.debit, aml.credit
FROM account_move_line aml
JOIN account_move am ON am.id = aml.move_id
JOIN account_account aa ON aa.id = aml.account_id
WHERE aa.company_id = :'company_id'::integer
  AND am.date >= :'date_from'::date
  AND am.date < :'date_to'::date
  AND am.state = 'posted'
  AND aml.state IS DISTINCT FROM 'valid'
ORDER BY am.id, aml.id;
