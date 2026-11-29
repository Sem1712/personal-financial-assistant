# Personal Financial Assistant Project Guidance

These are practical defaults for developing this project. Apply them where they help
keep the code clear, reliable, and easy to change; prefer a simpler approach when it
meets the need.

## Code and modules

- Keep transaction ingestion, financial analytics, decision support, and infrastructure
  responsibilities distinct. Give modules clear interfaces and avoid relying on another
  module's implementation details.
- Reuse focused shared modules for resources such as database access, model clients, and
  configuration. Keep shared code domain-neutral and cohesive.
- Prefer clear names, explicit types, and small functions. Add abstractions or
  dependencies when they solve a current need.
- Surface errors clearly rather than hiding them behind broad exception handling or
  silent fallbacks. Update documentation when behavior or public interfaces change.

## Runtime and data

- Use asyncio for runtime I/O when the surrounding call path is async. Avoid blocking
  the event loop; isolate unavoidable synchronous I/O and offload it as appropriate.
- Manage resource cleanup, cancellation, timeouts, and concurrency sensibly for each
  integration.
- Use SQLAlchemy's async APIs for database access and Alembic for schema migrations.
  Keep persistent application data in the project's PostgreSQL database.
- Keep model-specific behavior behind a client boundary so the inference provider can
  be configured or changed without spreading provider details through the application.
  Choose a provider that fits the feature's needs and data-handling expectations; the
  application is not limited to local model APIs.
- Do not commit credentials or include credentials or raw sensitive financial data in
  logs. Consider what financial data is sent to any external service and disclose or
  minimize it as appropriate.

## Financial behavior

- Use Decimal or integer minor units for monetary calculations, with explicit currency
  and rounding rules.
- Validate ingested data and avoid duplicate transactions when processing the same
  input again.
- Distinguish recorded facts, calculations, assumptions, and model-generated
  interpretations in analytics and recommendations.
- Explain the evidence and limitations behind financial-responsibility assessments and
  purchase guidance. Where known, disclose costs, interest, fees, and repayment
  assumptions when comparing payment options.
- Treat guidance as advisory. Missing or stale inputs and unavailable or invalid model
  responses should be clear to the user, not turned into confident affordability
  judgments. Do not execute purchases, transfers, or credit commitments.

## Tests and development tools

- Add focused pytest tests for new behavior and meaningful edge cases. Keep unit tests
  deterministic and isolate external services.
- Use integration tests for important contracts such as database persistence,
  migrations, and model API requests and responses. Use the project's PostgreSQL test
  setup for database integration tests.
- Keep model tests focused on request/response contracts and validation rather than
  exact generated wording. Live model-service checks should be optional and separate
  from the ordinary test suite.
- Use uv for Python dependencies and commands, Ruff for linting and formatting, and
  Pyright's strict mode for type checking where configured.
- Run the checks relevant to a change and report any important checks that could not
  be run, such as those requiring an unavailable database or model service.
