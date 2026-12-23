# `src/generation`

Writes the files of an approved plan. The plan itself is made in `src/engineer`.

- `service.py`: asks for all files at once, checks each, has the ones that fail corrected up to twice, and lets the model read
  them once more as a reviewer.
- `writing.py`: what the writer is told, and how its answer becomes files.
- `gate.py` and `artifact_checks.py`: what a file has to pass, without a model. `references.py` looks up whether an image tag
  or an action's version exists.
- `routes.py`: starts a run, streams it, and hands its files to governance as one change set.

There is no template here. A run that cannot produce a file that passes fails, and says which one and why.
