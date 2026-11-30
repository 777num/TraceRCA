# Hosted PR comparison acceptance

This documentation-only branch exercises the existing base/head comparison workflow on GitHub. It deliberately preserves the Agent source, synthetic dataset, and reviewed assertions so both checkouts execute the same approved suite.

The workflow must check out the PR base and exact head separately, create independent frozen environments, execute the approved base suite twice, and produce a comparable passing report. Results must be read from the workflow run and its artifact; this text is not itself execution evidence.

The separate controlled source-edit experiment remains the evidence that an actual SQL filter regression is detected. A passing documentation-only PR does not establish real-model accuracy or general causal diagnosis performance.
