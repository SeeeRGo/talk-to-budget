FROM ghcr.io/ggml-org/llama.cpp:server
ENV LLAMA_ARG_HOST=:: LLAMA_ARG_PORT=8080
CMD ["-hf", "skymizer/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M",  "--alias", "Qwen3-4B-Instruct-2507", "-c", "4096", "-t", "4", "-np", "1"]
