# Livepeer Inference Gateway node

Use **Livepeer → Livepeer · Inference Gateway** in a trusted local ComfyUI installation. The existing PymtHouse, remote frame and audio nodes keep their original behavior. This node makes billable requests with the machine user's credentials. Do not expose an unrestricted ComfyUI server to other users.

## Configure

Install requirements.txt with the Python interpreter ComfyUI uses. Save the key in that user's OS keyring. Substitute the exact HTTPS origin below. The command prompts for the key.

    python -m keyring set livepeer-ai-nodes https://gateway.example

Set the following variables for the ComfyUI process. PowerShell example with placeholder model IDs:

    $env:LIVEPEER_INFERENCE_ORIGIN = 'https://gateway.example'
    $env:LIVEPEER_INFERENCE_ROUTES = '{"chat-model":["/v1/chat/completions","/v1/responses"],"voice-agent":["/v1/realtime"]}'

Use only routes confirmed by the operator for each model. The current gateway lists chat and realtime models together without identifying their operations. The local mapping fills that gap. A model must still appear in the authenticated GET /v1/models at discovery and execution. An explicit endpoints array in a model record supersedes the local fallback. Neither workflow inputs nor schema servers can select a gateway.

Restart ComfyUI and refresh the picker. Enter a JSON messages array for chat or plain text for Responses. Realtime supports one text turn with transcript and 24 kHz PCM audio output. Continuous microphone sessions remain future work. Leave unused image or audio inputs disconnected. Unused output sockets return an empty string, blank image or silent sample.

## Media rollout

Only enable /v1/images/generations, /v1/images/edits and /v1/audio/transcriptions when the gateway routes them and lists the corresponding IDs. The pinned release supports generation and transcription forms. Its BiRefNet schema uses a legacy path, so edits stay hidden until a new reviewed manifest ships. Music and meshes are excluded.

The checked-in gateway_manifest.json maps exact model IDs to release URLs and SHA-256 digests. Refresh it from a reviewed ComfyStream release after checking asset hashes against the release. Discovery may advertise the identical openapi_url. A mismatch hides the operation. Document retrieval uses a separate client without gateway headers, a 1 MiB limit and one GitHub asset redirect. External references are unsupported. JSON constants are bound by the backend. Multipart image and audio bytes come from ComfyUI sockets.

Run tests from the project root with the node dependencies, pytest and pytest-asyncio installed.

    python -m pytest --confcutdir=tests tests -q

The tests use simulated inference. A live paid request, cancellation and billing reconciliation are separate rollout checks. Remove the configuration and use the existing nodes to roll back.
