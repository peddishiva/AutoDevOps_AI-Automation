FROM node:22-alpine
RUN apk add --no-cache python3 git
COPY container_validate.py /opt/autodevops/validate.py
COPY container_stage.py /opt/autodevops/stage.py
COPY node_reporter.cjs /opt/autodevops/node_reporter.cjs
USER 1000:1000
WORKDIR /work
ENTRYPOINT ["python3", "/opt/autodevops/validate.py"]
