# Formal Verification of Selected Ethereum Virtual Machine Bytecode Operations for Integer Overflow and Underflow Using the Algebraic Virtual Machine

- **Citation:** V. Rud and V. Peschanenko, *Problems in Programming*, 2026, No. 4, pp. 195–202.
- **Journal:** <https://pp.isofts.kiev.ua/index.php/ojs1/article/view/1077>
- **DOI:** <https://doi.org/10.15407/pp2026.04.195>

## Repository Structure

- `model/`: EVM fragment model specifications
  - `project.act`: model actions
  - `project.env_descript`: execution environment
- `config/ims_req.ap`: AVM configuration
- `tests-view/`: read-only copy of test directories with results
  - `tests-view/.../project.behp`: individual test scenarios;
    analogs of various bytecodes executed by the EVM
  - `tests-view/.../verdict/`: individual test results
    - `verdict/verdict.txt`: type and number of traces, action identifiers with the number of applications of each, list of non-applicable actions, trace generation time
    - `verdict/SuccessfulTermination*.mpr`: authoritative successful-termination traces
    - `verdict/SuccessfulTermination*.mpr.html`: visualizations of the corresponding `.mpr` traces
- `tools/`
  - `traceviewer/`: visualizer for `*.mpr`
  - `dup.py`, `push.py`, `swap.py`: auxiliary action generator tools
- `scripts/`:
  - `scripts/run.zsh`: test execution
    - `zsh scripts/run.zsh TEST-IDENTIFIER`: one test
    - `zsh scripts/run.zsh all`: all tests
    - `zsh scripts/run.zsh`: no argument; selection menu
  - `scripts/clean.zsh`: same arguments; removes generated files and copied inputs, keeps `project.behp`
- `tests/`: test directories for reproduction

## Reproduction Limitations

AVM is proprietary software of Private Enterprise "LitSoft" and is not publicly distributed:
it is omitted from this public repository and was provided only in the package for editors and reviewers (`avm/`).
Rerunning the tests requires authorized access to a compatible version of AVM.

## Reproduction Requirements

Tested reproduction environment: macOS on Apple Silicon.

`avm/evaluator`, static libraries in `avm/lib/`, and `avm/deps/z3/macos-x86_64/libz3.dylib` are built for `x86_64`.
Therefore, CMake builds `ims` for `x86_64`.
`avm/evaluator` and `ims` run on Apple Silicon using Rosetta 2.

Running the tests requires:

- macOS
- Rosetta 2
- Xcode Command Line Tools
- CMake 4.4.3 or newer
- `zsh`
- Python 3

## Reported Tests

| Directory     | Description               | Operands | Branching | Traces | Result                              |
| ------------- | ------------------------- | -------- | --------- | ------ | ----------------------------------- |
| `project-1-1` | 2 + 3                     | concrete | no        | 1      | no overflow                         |
| `project-1-2` | 5 − 2                     | concrete | no        | 1      | no underflow                        |
| `project-1-3` | 5 + (2<sup>256</sup> − 1) | concrete | no        | 1      | overflow                            |
| `project-1-4` | 2 − 3                     | concrete | no        | 1      | underflow                           |
| `project-1-5` | 2 + 3                     | concrete | yes       | 1      | no overflow                         |
| `project-1-6` | 5 − 2                     | concrete | yes       | 1      | no underflow                        |
| `project-1-7` | 5 + (2<sup>256</sup> − 1) | concrete | yes       | 1      | overflow                            |
| `project-1-8` | 2 − 3                     | concrete | yes       | 1      | underflow                           |
| `project-2-1` | a + b                     | symbolic | no        | 1      | overflow / no overflow conditions   |
| `project-2-2` | a − b                     | symbolic | no        | 1      | underflow / no underflow conditions |
| `project-2-3` | a + b                     | symbolic | yes       | 2      | overflow / no overflow conditions   |
| `project-2-4` | a − b                     | symbolic | yes       | 2      | underflow / no underflow conditions |
| `project-c1`  | Conformance testing       | concrete | no        | 1      | no overflow / no underflow          |
