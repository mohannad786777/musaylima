# يُبنى من جذر المستودع:  docker build -f mcp-server/Dockerfile -t musaylima-mcp .
FROM node:22-alpine
WORKDIR /app
COPY data /app/data
COPY mcp-server/server.js mcp-server/package.json /app/mcp-server/
ENV DATA_DIR=/app/data PORT=8787 NODE_ENV=production
EXPOSE 8787
CMD ["node", "--max-old-space-size=300", "/app/mcp-server/server.js"]
