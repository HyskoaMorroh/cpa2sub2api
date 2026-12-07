"""Apply the private route binding hooks to the pinned official CPA Go source."""

from pathlib import Path
import sys


def main(root):
    root = Path(root)
    overlay = Path(__file__).parent
    module = (root / "go.mod").read_text(encoding="utf-8").splitlines()[0].split()[1]
    edits = {}

    def replace(path, expected, replacement):
        path = root / path
        original = edits.get(path, path.read_text(encoding="utf-8"))
        if original.count(expected) != 1:
            raise ValueError(f"unexpected upstream anchor in {path.name}")
        edits[path] = original.replace(expected, replacement, 1)

    replace("internal/api/server.go", "\tengine.Use(logging.GinLogrusLogger())",
            "\tengine.Use(s.cpa2sub2apiPinMiddleware())\n\tengine.Use(logging.GinLogrusLogger())")
    auth = "func accessAuthMiddleware(manager *sdkaccess.Manager, realtimeError bool) gin.HandlerFunc {\n\treturn func(c *gin.Context) {"
    replace("internal/api/server_middleware.go", auth, auth + "\n"
            "\t\tif handlers.CPA2Sub2APIPin(c.Request.Context()) != \"\" {\n"
            "\t\t\tmiddleware.CaptureAuthenticatedRequestBody(c)\n"
            "\t\t\tif !c.IsAborted() { c.Next() }\n\t\t\treturn\n\t\t}\n")
    middleware = root / "internal/api/server_middleware.go"
    if f'"{module}/sdk/api/handlers"' not in edits[middleware]:
        replace("internal/api/server_middleware.go", "import (", f'import (\n\t"{module}/sdk/api/handlers"')
    replace("sdk/api/handlers/handlers.go", "\tif requestCtx != nil {\n\t\tparentCtx = httptransport.InheritDecorator",
            "\tif requestCtx != nil {\n\t\tparentCtx = WithCPA2Sub2APIPin(parentCtx, CPA2Sub2APIPin(requestCtx))\n"
            "\t\tparentCtx = httptransport.InheritDecorator")
    websocket = "\tif sourceReq == nil {\n\t\treturn \"\", nil\n\t}\n\tauthBody := payload"
    replace("sdk/api/handlers/openai/openai_responses_websocket.go", websocket,
            websocket.replace("if sourceReq == nil {", "if sourceReq == nil || handlers.CPA2Sub2APIPin(sourceReq.Context()) != \"\" {"))
    function = "func pinnedAuthIDFromContext(ctx context.Context) string {"
    implementation = '''type cpa2sub2apiMandatoryPin struct{}

func WithCPA2Sub2APIPin(ctx context.Context, authID string) context.Context {
	if authID == "" { return ctx }
	return context.WithValue(WithPinnedAuthID(ctx, authID), cpa2sub2apiMandatoryPin{}, authID)
}

func CPA2Sub2APIPin(ctx context.Context) string {
	if ctx == nil { return "" }
	id, _ := ctx.Value(cpa2sub2apiMandatoryPin{}).(string)
	return id
}

'''
    replace("sdk/api/handlers/handlers_context.go", function, implementation + function +
            '\n\tif authID := CPA2Sub2APIPin(ctx); authID != "" { return authID }')
    for name in sorted(overlay.glob("cpa2sub2api_pin*.go")):
        destination = root / "internal" / "api" / name.name
        if destination.exists():
            raise ValueError(f"overlay already exists in {destination.name}")
        edits[destination] = name.read_text(encoding="utf-8").replace("__CPA_MODULE__", module)
    for path, text in edits.items():
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
