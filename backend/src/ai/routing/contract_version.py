# SPDX-License-Identifier: Apache-2.0
"""The version of the agreement between a prompt and the gate that judges its answer.

The semantic cache keys on the model, the prompt and the parameters. None of those change when the product's idea of a
CORRECT answer does, so an answer the gate would refuse today could be served again from the cache. That happened twice.

Bump it when something changes what a correct answer looks like: the answer format in `generation/writing.py`, a rule in
`generation/gate.py` or `generation/artifact_checks.py`, or a readiness check that decides whether a file is accepted. Do
not bump it for a log line or a docstring. A needless bump costs a cold cache and nothing else, so err towards it.

A number and not a hash of the sources: a hash changes with every comment, and a number is a decision in the diff.
`test_the_contract_version_is_in_the_cache_key` fails if the key stops including it.
"""

from __future__ import annotations

from typing import Final

#: 1 to 3 belong to the generator that filled in templates. 4 is the writer that produces a plan's files and nothing else:
#: another answer format, and other rules for what is accepted.
GENERATION_CONTRACT_VERSION: Final[int] = 4
