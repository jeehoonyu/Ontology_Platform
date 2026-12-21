# Document AI in Ontology Manager

Open /workspace/ontology and select Document AI. Choose Use example, paste text, or select a file. Extraction uses a local Ollama installation on the backend host. The default model is gemma3:4b. Set DOCUMENT_AI_MODEL to an installed local tag before starting the backend to change it. No API keys or inference URL are accepted from the browser. Run a local-only Ollama service with cloud access disabled for sensitive deployments. The service must be reachable on the backend loopback interface at port 11434. No model weights are committed.

Text, Markdown and CSV use UTF-8. For PDF and DOCX install the optional dependencies with python -m pip install -r oms/requirements-documents.txt. Limit uploads to 4 MB, 30 PDF pages and 16,000 extracted characters. Scanned documents need OCR elsewhere. Only use trusted documents. Confirm extraction quality before saving. Documents are submitted to the application server and text is passed to its local model. Consider server temporary files and model logging when choosing a deployment.

## Workflow

1. Extract named entities and directed links. The application checks name presence, endpoint order and verbatim excerpts after whitespace normalization. It drops duplicates and unsupported candidates. This lexical check cannot establish that a claim is true or that the model interpreted negation correctly.
2. Edit names and types, remove incorrect entries or add missing relationships. Use left-to-right predicate wording as it appears in the excerpt. Removing an entity removes incident links.
3. Ask questions about the current edited records. Try "Who supplies Meridian?", "Count entities by type" and "List relationships". Known questions resolve directly. Other questions use a constrained local model query plan. The server filters and counts records without executing generated code or SQL. Inspect the displayed plan and matching rows. No global search, forecasting or cross-document reasoning is implied.
4. Confirm review to create project datasets and generator drafts. The UI uses the default project. Only reviewed fields, supporting excerpts, document name, text fingerprint and reviewer identity are saved. The text fingerprint refers to the edited text. Excerpts may contain sensitive information.
5. Use Apply reviewed graph in the same dialog for connected records. This requires edit and deploy permissions. It creates an entity object type, an evidence record type when links exist, object instances, predicate-specific link types and directed links with evidence. Individual draft review is available separately. Applying an individual draft first disables combined application for that batch. Reimports are independent batches. Names are deduplicated within an extraction only.

## Verification

Run python oms/ci_backend.py oms/test_document_ai.py. The browser test uses an extraction fixture by default. Set REAL_DOCUMENT_AI=1 for a real model run with the default local model. Manual verification used an isolated SQLite database and browser widths 375, 768, 1024, 1280, 1366 and 1600. This sample is a workflow test, not an accuracy benchmark.
