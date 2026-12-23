// The application of the tests: it needs a secret to start, and says which version it is.
if (!process.env.SESSION_SECRET) {
  console.error("SESSION_SECRET is missing");
  process.exit(3);
}
require("http")
  .createServer((request, response) => {
    if (request.url === "/healthz") return response.end("ok");
    response.end(`version 1, secret of ${process.env.SESSION_SECRET.length} letters`);
  })
  .listen(3000, () => console.log("listening on 3000"));
