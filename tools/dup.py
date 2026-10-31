# Run from the repository root: `python3 tools/dup.py`
# Generates DUP{1..16} actions
for n in range(1, 17):
    print(f"""DUP{n} = (
  (
    (gas >= Gverylow)
    && (spEmpty + {n} <= sp <= spMax - 1)
  ) -> (
    ("") (
      (pc = pc + 1)
      && (gas = gas - Gverylow)
      && (sp = sp + 1)
      && (s(sp + 1) = s(sp - {n} + 1))
    )
  )
),\n""")
