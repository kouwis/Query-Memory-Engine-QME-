"""The column picker. Which columns will people ask for next?

People often ask about the city. So when somebody asks about the product, the engine reads the city with it, and the
next question about cities is answered from the memory. The time budget has the last word.
"""


class ColumnPicker:
    def __init__(self, engine):
        self.engine, self.memory, self.settings = engine, engine.memory, engine.settings
        self.guesses = {}               # table -> {"columns": the columns we guessed, "wrong": wrong guesses in a row}

    def candidates(self, question):
        """The columns to try, the best one first."""
        info = question.table
        self.engine.budget.look_at(info)

        # 1. columns that other summaries of this table have
        kept = [c for summary in self.memory.summaries(info.key) for c in summary.dims]
        # 2. columns that people asked for
        counts = self.memory.counts(info.key, self.settings.max_age_days)
        asked = sorted((c for c, n in counts.items() if n >= 1.5), key=lambda c: -counts[c])
        # 3. a guess: what the AI suggested, then the columns with few different values
        guess = []
        if self.settings.guess and self.wrong_guesses(info.key) < self.settings.wrong_guesses:
            guess = self.engine.dictionary.suggested(info.key) + self.small_columns(info)

        out = []
        for column in kept + asked + guess:
            if column not in out:
                out.append(column)
        return out

    def small_columns(self, info):
        """Columns with few different values, text before numbers."""
        found = [c for c, different in info.distinct.items()
                 if 1 < different <= self.settings.many_values and info.kinds[c] in ("text", "int")]
        return sorted(found, key=lambda c: (info.kinds[c] != "text", info.distinct[c]))

    def wrong_guesses(self, table):
        return self.guesses.get(table, {}).get("wrong", 0)

    def note(self, question, plan):
        """Remember which columns nobody asked for, so that we can judge them later."""
        info = question.table
        counts = self.memory.counts(info.key, self.settings.max_age_days)
        guessed = set()
        for column in plan.dims:
            if column not in question.dims and column != info.date and counts.get(column, 0) < 1:
                guessed.add(column)
        self.guesses[info.key] = {"columns": guessed, "wrong": self.wrong_guesses(info.key)}

    def judge(self, question, had_to_read):
        """Did the columns that we guessed help this question?"""
        mine = self.guesses.get(question.table.key)
        if not mine or not mine["columns"]:
            return
        if question.dims & mine["columns"]:
            mine["wrong"] = 0
        elif had_to_read:
            mine["wrong"] += 1
