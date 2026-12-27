"""Hard questions: JOIN, AVG, COUNT DISTINCT, MIN, MAX, CASE, questions inside questions, windows and subtotals.

The idea: only the big table is slow. So we take the big table out of the question, put its summary in the same place,
and let PostgreSQL do everything else exactly as it was written:

    SELECT c.country, AVG(s.amount) FROM sales s JOIN customers c ON c.id = s.customer GROUP BY c.country
becomes
    SELECT c.country, SUM(s.s0) / SUM(s.n0) FROM memory s JOIN customers c ON c.id = s.customer GROUP BY c.country
                                                 ^ one row per customer instead of a hundred million sales

    question_rewriter.py    looks at the whole question and finds every SELECT that reads a big table
    block_rewriter.py       writes one such SELECT again, for the rows of a summary
      small_joins.py          joins with small tables, like customers and products
      count_distinct.py       COUNT(DISTINCT x)
      totals.py               SUM, COUNT, AVG, MIN and MAX
    answerer.py             finds the summaries, sends their rows to PostgreSQL, and reads what is missing
    wishes.py               decides in a quiet moment which new summaries are worth making
"""
from .answerer import HardQuestions

__all__ = ["HardQuestions"]
