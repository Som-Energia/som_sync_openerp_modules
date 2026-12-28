-- The cron selects by move date; the balance exports use line dates.
SELECT am.id AS move_id, aml.id AS line_id, am.date AS move_date,
       aml.date AS line_date, aa.code, aa.odoo_account_code, aml.debit, aml.credit
FROM account_move_line aml
JOIN account_move am ON am.id = aml.move_id
JOIN account_account aa ON aa.id = aml.account_id
WHERE aa.company_id = :'company_id'::integer
  AND am.state = 'posted'
  AND aml.state = 'valid'
  AND (aml.debit <> 0 OR aml.credit <> 0)
  AND (am.date >= :'date_from'::date AND am.date < :'date_to'::date)
      IS DISTINCT FROM
      (aml.date >= :'date_from'::date AND aml.date < :'date_to'::date)
ORDER BY am.id, aml.id;
