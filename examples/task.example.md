Implement one bounded change.

Add a pure function `clamp(value: int, lower: int, upper: int) -> int` to a new module `src/demo_math.py`.

Requirements:

- raise `ValueError` when `lower > upper`;
- return `lower` when the value is below the range;
- return `upper` when the value is above the range;
- otherwise return the original value;
- add deterministic tests;
- modify no unrelated files;
- do not commit or push.
