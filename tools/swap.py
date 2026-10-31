# Run from the repository root: `python3 tools/swap.py`
# Generates SWAP{1..16} actions
for n in range(1, 17):
    print(f"""SWAP{n} = (
  (
    (gas >= Gverylow)
    && (sp >= spEmpty + {n} + 1)
  ) -> (
    ("") (
      (pc = pc + 1)
      && (gas = gas - Gverylow)
      && (s(sp) = s(sp - {n}))
      && (s(sp - {n}) = s(sp))
    )
  )
),\n""")
