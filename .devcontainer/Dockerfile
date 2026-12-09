FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

# The base image ships a Yarn apt source whose signing key has expired, which
# makes apt-get update fail and breaks the docker-in-docker feature install.
RUN rm -f /etc/apt/sources.list.d/yarn.list
