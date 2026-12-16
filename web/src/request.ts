export async function request(path: string, body?: object) {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Konden": "1", "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    if (response.status === 409) throw new Error((await response.json()).detail);
    throw new Error("请求没有完成，请检查本地服务。");
  }
  return response;
}
