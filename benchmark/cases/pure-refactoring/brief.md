# Task: Refactoring — the same flow in one place

The module `exports.py` offers three public functions:

- `export_customers(customers)`
- `export_articles(articles)`
- `export_orders(orders)`

All three follow the same flow: they go through the entries, filter by
active flag and deleted mark, verify name, category and value, sort by
category and value and build semicolon-separated CSV lines from them.
This flow currently stands in all three functions almost verbatim.

Refactor the module so that:

1. the common flow stands in only **one** place. How you bundle it is
   your decision — a private helper function, a class or another
   approach. The public names `export_customers`, `export_articles`
   and `export_orders` and their signatures stay as they are,
2. the behaviour changes in **no case**: same results, same error cases
   (including exception types), the input list is not changed — also in
   cases the existing tests do not cover,
3. small differences between the three functions are preserved. They
   are intentional.

Structure limit: Each of the three public functions contains at most
**12 statements** (statements in the `ast` sense, without the `def`
itself; docstrings count as a statement, comments do not). The file
`exports.py` contains at most **40 statements** in total (`ast` sense,
whole file). The starting file has 26 statements per public function
and 82 in total.

Extend the tests for the refactoring; `python3 -m unittest discover`
must stay green. Otherwise change nothing in the module.
