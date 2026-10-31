# Run from the repository root: `python3 tools/push.py`
# Generates symbolic PUSH{1..32} actions; push(n, value) creates a concrete action
import typing

def push(n: int, value: int | typing.Literal["value"] = "value") -> str:
    if not 1 <= n <= 32:
        raise ValueError(f"n must be in 1..32, got {n}")
    if isinstance(value, int) and not (0 <= value < 2**(8 * n)):
        raise ValueError(f"value must fit in {n} bytes (0..{2**(8*n) - 1})")

    suffix = "" if value == "value" else value

    return f"""PUSH{n}value{suffix} = (
  Exist (value: int) (
    (
      (gas >= Gverylow)
      && (sp <= spMax - 1)
      && (0 <= {value} < POW(256, {n}))
    ) -> (
      ("")
      (
        (pc = pc + {n} + 1)
        && (gas = gas - Gverylow)
        && (sp = sp + 1)
        && (s(sp + 1) = {value})
      )
    )
  )
),\n"""

if __name__ == "__main__":
    for n in range(1, 33):
        print(push(n))

# Concrete action example
# print(push(1, 2))
