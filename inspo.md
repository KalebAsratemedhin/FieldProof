Python + Cloudflare Workers Dev — Build Telegram Photo & Document Verification Bot ($300)
Posted 53 minutes ago
Worldwide

Summary
Looking for a strong Python + Telegram Bot API developer to build a lightweight, reliable Telegram bot that guides field users through a multi-step photo/document upload workflow across multiple group chats (~50–80 groups), verifies submitted photos and signed/stamped documents using OCR + a Vision LLM API, and forwards verified files to a central ops channel.

Core Requirements
- Multi-group Telegram webhook bot (Cloudflare Workers + Durable Objects / Containers, or clean serverless Python stack) with strict deduplication so retries never double-post or double-forward
- Per-job state machine: user claims a job via button, uploads required photos in sequence, bot cross-checks numbers/fields across photos and verifies a real signature or stamp on the final document
- Clean fallback/escape hatch so users never get stuck if a photo fails verification multiple times
- Clean, modular GitHub repo with automated tests, env-var config, one-command deploy, and structured JSON event logging + a simple health/status endpoint so I and my AI engineering tools can easily inspect logs, maintain, and redeploy it
- Potential ongoing part-time work after v1

To show you read the full post, start your answer to Question 1 with the name of Cloudflare's CLI tool in lowercase (one word, then a dash).