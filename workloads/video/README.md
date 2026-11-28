# FFmpeg worker image

This is an initial CPU-based FFmpeg image for checking worker deployment. The
same built image has been loaded on the four initial workers, and a local
archive and checksum are described in `artifacts/images/README.md`. The Ubuntu
tag and package versions used by a rebuild can change, so record the image ID
and FFmpeg version for every run and pin the base digest and packages before
the final evaluation. This image does not yet implement segmented jobs,
checkpointing, or handoff.
