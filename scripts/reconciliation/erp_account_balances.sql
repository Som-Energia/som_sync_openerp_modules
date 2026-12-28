-- Group by destination code, including unmapped source codes for review.
SELECT COALESCE(NULLIF(aa.odoo_account_code, ''), aa.code) AS account_code,
       COUNT(*) AS lines,
       SUM(aml.debit) AS debit,
       SUM(aml.credit) AS credit,
       SUM(aml.debit - aml.credit) AS balance
FROM account_move_line aml
JOIN account_account aa ON aa.id = aml.account_id
JOIN account_move am ON am.id = aml.move_id
WHERE aa.company_id = :'company_id'::integer
  AND aml.date >= :'date_from'::date
  AND aml.date < :'date_to'::date
  AND am.state = 'posted'
  AND aml.state = 'valid'
  AND (aml.debit <> 0 OR aml.credit <> 0)
GROUP BY 1
ORDER BY 1;
