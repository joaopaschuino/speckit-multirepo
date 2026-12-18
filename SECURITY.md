# Security notes

## Veracode: log forging in Spec Kit core scripts

In consumer repositories, `.specify/scripts/python/setup_plan.py`,
`.specify/scripts/python/create_new_feature.py`, and
`.specify/scripts/python/setup_tasks.py` are installed by
[Spec Kit core (`github/spec-kit`)](https://github.com/github/spec-kit), not
by the multirepo extension.

Review log-forging findings in those files in the context of the consumer
repository. Record them in Veracode as false positives if review confirms
they are not exploitable, or as mitigated if a compensating control is in
place. If the finding requires a code fix, report it upstream to Spec Kit
core rather than patching this extension.
