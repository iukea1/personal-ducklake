# SEC 8-K item codes and Form 3/4/5 reporting owners (fields of files the SEC stages already read)

## sec_filing_items
8-K item codes per EDGAR filing, from the `items` field of the same submissions JSON that fills sec_filings
(stages sec_bulk_filings from the nightly submissions.zip, and sec_filings per CIK; history shards included, so it
covers every filing since 1993). Bronze: SEC's comma list as sent. Only filings with a non-empty items field are
stored: ~3.37M rows, 8-K 2.10M and 8-K/A 87k, plus Form D (Reg D items like '06b,3C.1'), D/A, EFFECT, REGDEX. Grain: one row per (CIK, filing), like sec_filings; key (issuer_cik,
accession_number). TRAPS: codes before 2004-08-23 use the old numbering ('5', '7', '12'; Item 12 = results of
operations from 2003-03-28); since then 'N.NN' ('2.02' results of operations = the earnings release, '5.02'
officer changes, '8.01' other events, '9.01' exhibits). Read lake.earnings_releases_sec for earnings dates. Join
sec_filings on (issuer_cik, accession_number) for accepted_at.

- issuer_cik: Key part. 10-digit CIK whose EDGAR history lists the filing (the filer), as in sec_filings.
- accession_number: Key part. EDGAR accession with dashes; joins sec_filings.
- form: Form type of the filing, as in sec_filings ('8-K', '8-K/A', ...).
- items: Item codes as SEC lists them, comma-separated, e.g. '2.02,9.01'. Never empty.
- retrieved_at: @LOAD

## insider_owners
Reporting owners of each Form 3/4/5 with their relationship to the issuer and the filing's Rule 10b5-1 box (stages
insider_bulk: SEC Form 345 data sets REPORTINGOWNER.tsv RPTOWNER_RELATIONSHIP / RPTOWNER_TITLE / RPTOWNER_TXT and
SUBMISSION.tsv AFF10B5ONE; insider_filings: the XML reportingOwnerRelationship and aff10b5One). Bronze: typed only
(the relationship list 'Director,Officer' becomes four flags). Grain: one row per (filing, owner); key (issuer_cik,
accession_number, owner_cik). Every filing in the data sets has rows, transaction filings or not (Form 3s
included): ~4.87M rows 2006 on. TRAPS: an owner can hold several roles (Director and Officer); aff_10b5_one exists only on forms filed
since 2023-04-01 (NULL before, and NULL when left blank); officer_title is free text ('CEO', 'Chief Executive
Officer', 'See Remarks'). Join insider_transactions / insider_activity on (accession_number, reporting_owner_cik =
owner_cik), or read lake.insider_activity_roles.

- issuer_cik: Key part. 10-digit CIK of the company whose securities the filing reports.
- accession_number: Key part. Filing accession with dashes; joins insider_transactions and sec_filings.
- owner_cik: Key part. Reporting owner's CIK as filed (10 digits); equals insider_transactions.reporting_owner_cik for
  the first owner.
- owner_index: 0-based position of the owner in the filing; 0 is the owner insider_transactions attributes the
  lines to.
- owner_name: Owner name as filed ('Cook Timothy D', 'Vanguard Group Inc').
- is_director: The owner checked Director.
- is_officer: The owner checked Officer.
- is_ten_percent_owner: The owner checked 10% Owner.
- is_other: The owner checked Other (see other_text).
- officer_title: Officer title as filed; NULL when none.
- other_text: Description of an Other relationship ('Trustee', 'Member of a Group'); NULL when none.
- aff_10b5_one: The filing's Rule 10b5-1 checkbox: TRUE = a reported trade was made under a 10b5-1 plan; NULL on
  forms before 2023-04-01 and when blank. Same value on every owner row of the filing.
- retrieved_at: @LOAD
