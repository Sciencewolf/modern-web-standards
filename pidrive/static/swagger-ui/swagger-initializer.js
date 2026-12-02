// Pi Drive: Swagger UI bootstrap. Kept out of the HTML so the CSP can forbid inline scripts.
window.addEventListener("load", function () {
  window.ui = SwaggerUIBundle({
    url: "/openapi.yaml",
    dom_id: "#swagger-ui",
    deepLinking: true,
    displayRequestDuration: true,
    showExtensions: true,
    supportedSubmitMethods: ["get", "head", "post", "put", "patch", "delete", "options"],
    presets: [SwaggerUIBundle.presets.apis],
    layout: "BaseLayout",
  });
});
