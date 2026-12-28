-- Include manual entries too. Account codes belong to the root company.
SELECT aa.code_store ->> split_part(rc.parent_path, '/', 1) AS account_code,
       COUNT(*) AS lines,
       SUM(aml.debit) AS debit,
       SUM(aml.credit) AS credit,
       SUM(aml.debit - aml.credit) AS balance
FROM account_move_line aml
JOIN account_account aa ON aa.id = aml.account_id
JOIN res_company rc ON rc.id = aml.company_id
WHERE aml.company_id = :'company_id'::integer
  AND aml.date >= :'date_from'::date
  AND aml.date < :'date_to'::date
  AND aml.parent_state = 'posted'
  AND (aml.debit <> 0 OR aml.credit <> 0)
GROUP BY 1
ORDER BY 1;
