import { NextResponse } from "next/server";
import { SERVER_API_BASE } from "../../public-api";
export async function POST(request: Request) {
  const { token, password } = await request.json();
  if (typeof token !== "string" || typeof password !== "string")
    return NextResponse.json({ message: "请求无效" }, { status: 400 });
  const upstream = await fetch(`${SERVER_API_BASE}/public/share/${encodeURIComponent(token)}`, {
    headers: { "X-Page-Password": password, "X-Forwarded-Proto": "https" },
    cache: "no-store",
  });
  const body = await upstream.json().catch(() => ({ message: "验证失败" }));
  const response = NextResponse.json(body, { status: upstream.status });
  response.cookies.set(`showra_access_${token}`, "", {
    path: `/s/${token}`,
    maxAge: 0,
  });
  return response;
}
