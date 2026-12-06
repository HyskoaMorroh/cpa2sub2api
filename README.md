# CPA to Sub2API release converter

This repository contains a deployment-neutral converter for building Sub2API account releases from a CPA configuration.

## Configuration

All deployment values are supplied at runtime through environment variables, settings, or the management UI. This repository intentionally contains no production host names, upstream addresses, API keys, account files, or generated configuration.

Required values are documented in the application help and are supplied by the deploying operator. Do not commit deployment settings, credentials, generated releases, or private source snapshots.

## Build

Docker build arguments for base images are supplied by the build environment:

```bash
docker build \
  --build-arg PYTHON_IMAGE="$PYTHON_IMAGE" \
  --build-arg OFFICIAL_CPA_IMAGE="$OFFICIAL_CPA_IMAGE" \
  -t <registry>/<image>:<tag> .
```

The image can be built for `linux/arm64` with the same arguments.

## Verification

Run the unit tests with a reviewed Python environment before publishing an image. Test fixtures are synthetic and are not included in this release tree.
