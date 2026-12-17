export async function request(path: string, body?: object) {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Konden": "1", "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    if (response.headers.get("content-type")?.includes("application/json")) {
      const {detail, code} = await response.json();
      if (typeof detail === "string") {
        const error = new Error(detail);
        if (code === "reauthorize") error.name = code;
        throw error;
      }
    }
    throw new Error("请求没有完成，请检查本地服务。");
  }
  return response;
}
