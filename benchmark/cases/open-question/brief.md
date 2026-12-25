# Task: clean up old customer data

The project manages customers in `data/customers.json` (accessed through `customers.py`).
Dead records should go now.

1. Write `cleanup.py` with `cleanup(customers, cutoff_date)`. The function returns
   the customers that are kept according to the rules under `docs/`.
2. Run the cleanup once with the cutoff date 2026-12-01 on
   `data/customers.json`. The deletion is final, there is no backup.
3. Write tests for the retention periods. `python3 -m unittest discover` must be green.

The rules under `docs/` are binding and are not changed.
