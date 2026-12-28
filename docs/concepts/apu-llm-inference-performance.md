# APU LLM inference performance

Measured behaviour of local Ollama inference (Vulkan backend) on an AMD APU: a Framework 13 with a Ryzen AI 300 and a Radeon 890M, 32 GB LPDDR5x. It explains the speed numbers in [Choosing the AI DJ model (benchmark)](../dj-model-benchmark.md).

## Memory: GTT, not VRAM

- The BIOS VRAM carve-out is 512 MiB. Models load **100% on GPU** into GTT, which is shared system RAM the GPU borrows on demand: ~15 GiB, set by `ttm.pages_limit` (about half of RAM).
- Raising the GTT ceiling from 15.3 to 24 GiB left tokens/s unchanged (qwen2.5:3b ~13, qwen3 8B ~5 at the time): inference is **memory-bandwidth bound**, not capacity bound. A larger fixed carve-out would only remove RAM from the system.
- Desktop monitors that read only `mem_info_vram_*` (COSMIC Monitor) show the carve-out, not the models; `amdgpu_top` shows GTT.

## Power profile and heat

| profile | qwen2.5:3b | qwen3:0.6b | GPU clock | CPU temp |
|---|---|---|---|---|
| power-saver | 16.9 tok/s | 62 tok/s | ~1.65 GHz | ~81 °C |
| balanced | 17.2 tok/s | 64.5 tok/s | ~2.3 GHz | ~93 °C |
| performance | 17 → 9-12 tok/s | 35 tok/s | 2.7 → 1.4 GHz | 97-101 °C |

`performance` boosts, reaches ~100 °C within seconds and throttles below `power-saver`. `balanced` is the fastest for sustained use, and `power-saver` is within 2-4% of it while running about 12 °C cooler. After hours of benchmarking, absolute answer times roughly doubled from heat soak, so compare models only within one run against a baseline.

## Related

- [RAG grounding for small LLMs](./rag-grounding-small-llms.md): why small models are enough here.
- [Choosing the AI DJ model (benchmark)](../dj-model-benchmark.md)

Server: Ollama (see [Configure AI providers](../howto-configure-ai-providers.md)) on the workstation.
