# Container deployment

The image is deployment-neutral. Supply CPA source configuration and all target settings at runtime.

Do not build host names, API keys, model lists, or private configuration into the image.

For ARM64 hosts, build with `--platform linux/arm64` and the base-image build arguments required by the Dockerfile.
