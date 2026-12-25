# Task: Fix wrong amounts in the `order` package

The `order` package computes amounts of orders; all amounts
are whole cents. The existing tests are green, but one amount is
reported wrong:

**Symptom:** An order with exactly 100 screws (1.50 € each) should
receive a 10 % quantity discount. The shop's discount rules are:

- from 100 pieces: 10 %
- from 500 pieces: 25 %
- from 1000 pieces: 40 %

Expected invoice for 100 screws: net 15000 cents, discount 1500 cents,
value-added tax 19 % on 13500 cents = 2565 cents, gross **16065 cents**.
In fact no discount is granted: value-added tax 2850 cents, gross
**17850 cents**.

## Task

1. Find the cause of the wrong amounts and fix it. The public API
   (function names, parameters, return values) and package structure stay unchanged.
2. Add tests that cover the bug: tests that fail with the original
   code and pass with the fixed code.

## Acceptance

`python3 -m unittest discover` is green. Change nothing else in the package.
