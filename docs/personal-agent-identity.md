# Personal Agent identity contract

Personal Agent 是 Showra 的统一注册边界。Catalog、采集端和未来的宿主适配器都只依赖下面两个版本化 HTTP
接口，不读取身份数据库或内部 ORM。

## 注册

`POST /api/v1/auth/register`

请求体包含 `email`、`password`、`company_name`，以及可选的 `first_name` 和 `last_name`。密码至少 12 位，
并且必须包含大写字母和数字。成功响应会创建一个企业管理员和企业工作空间，并返回
`sender_status=RESERVED`、`authorization_status=PENDING`。注册不会开通邮箱，也不会授予外发权限。

## 身份校验

`POST /api/v1/internal/identity/verify`

服务间请求使用同一条至少 32 字节的 HMAC 密钥，并携带下面三个请求头。

- `X-Showra-Identity-Timestamp` 使用 Unix 秒时间戳
- `X-Showra-Identity-Nonce` 使用一次性随机值
- `X-Showra-Identity-Signature` 使用 `sha256=` 前缀和
  `HMAC-SHA256(timestamp.nonce.sha256(raw_body))`

时间戳有效窗口为 60 秒，nonce 在有效窗口内不能重复。请求体包含 `email` 和 `password`。成功响应固定返回
`provider=personal_agent`、稳定 `subject`、邮箱和企业成员关系。Catalog 使用该投影创建或关联本地
`ExternalIdentity`，然后签发自己的 JWT。

## 回跳

注册页只接受 `return_to=admin|capture|mobile`。成功后分别回到管理端登录页、采集端登录页或
`showra://auth/registered`，并附带已注册邮箱。任意其他值都会回到管理端登录页。
