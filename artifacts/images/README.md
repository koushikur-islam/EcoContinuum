# Worker image archive

The setup stores `ecocontinuum-ffmpeg-setup.tar` locally here, with its
SHA-256 checksum alongside it. It is a Docker image archive, not a production
workload or experimental result. The archive is excluded from Git because it
is large; publish it separately with the checksum for artifact reviewers.

After verifying the checksum, load it with `docker load -i` on a worker. The
image is tagged `ecocontinuum/ffmpeg:setup`. The matching Dockerfile is in
`workloads/video/`. This setup image is a starting point; future evaluation
needs recorded image IDs, an exact software environment, and a workload
implementation.
