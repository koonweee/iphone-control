use anyhow::{Context, Result, ensure};
use axum::{
    Json, Router,
    extract::{Request, State},
    http::{StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::get,
};
use jsonwebtoken::{Algorithm, DecodingKey, Validation, decode, decode_header, jwk::JwkSet};
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    env::var,
    sync::Arc,
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use tokio::sync::Mutex;

const SCOPE: &str = "iphone:control";
#[derive(Deserialize)]
struct Claims {
    sub: String,
    scope: String,
}
struct OAuth {
    issuer: String,
    owner: [u8; 32],
    resource: String,
    keys: Mutex<Option<(Instant, JwkSet)>>,
    client: reqwest::Client,
}
impl OAuth {
    async fn verify(&self, token: &str) -> Result<()> {
        let header = decode_header(token)?;
        ensure!(header.alg == Algorithm::RS256, "Wrong algorithm");
        let kid = header.kid.context("Missing kid")?;
        let mut cache = self.keys.lock().await;
        if cache
            .as_ref()
            .is_none_or(|(at, _)| at.elapsed() > Duration::from_secs(900))
        {
            let keys = self
                .client
                .get(format!("{}.well-known/jwks.json", self.issuer))
                .send()
                .await?
                .error_for_status()?
                .json::<JwkSet>()
                .await?;
            *cache = Some((Instant::now(), keys));
        }
        let jwk = cache
            .as_ref()
            .unwrap()
            .1
            .find(&kid)
            .context("Unknown signing key")?;
        let mut v = Validation::new(Algorithm::RS256);
        v.set_required_spec_claims(&["exp", "iss", "aud", "sub"]);
        v.set_audience(&[&self.resource]);
        v.set_issuer(&[&self.issuer]);
        v.validate_nbf = true;
        v.leeway = 10;
        let c = decode::<Claims>(token, &DecodingKey::from_jwk(jwk)?, &v)?.claims;
        ensure!(
            Sha256::digest(c.sub.as_bytes())[..] == self.owner
                && c.scope.split_ascii_whitespace().any(|x| x == SCOPE),
            "Denied"
        );
        Ok(())
    }
}
enum Auth {
    Local(String),
    Remote(OAuth),
}
async fn authorize(State(auth): State<Arc<Auth>>, req: Request, next: Next) -> Response {
    let token = req
        .headers()
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or_default();
    let (ok, challenge) = match auth.as_ref() {
        Auth::Local(secret) => (
            bool::from(secret.as_bytes().ct_eq(token.as_bytes())),
            "Bearer".into(),
        ),
        Auth::Remote(o) => (
            o.verify(token).await.is_ok(),
            format!(
                "Bearer resource_metadata=\"{}/.well-known/oauth-protected-resource/mcp\", scope=\"{SCOPE}\"",
                o.resource.trim_end_matches("/mcp")
            ),
        ),
    };
    if !ok {
        return (
            StatusCode::UNAUTHORIZED,
            [(header::WWW_AUTHENTICATE, challenge)],
        )
            .into_response();
    }
    next.run(req).await
}
pub fn protect(router: Router, client: reqwest::Client) -> Result<Router> {
    let mut public = Router::new();
    let auth = match var("AUTH_MODE").as_deref().unwrap_or("local") {
        "local" => {
            let secret = crate::secret("TOKEN_FILE")?;
            ensure!(secret.len() >= 32, "Local token too short");
            Auth::Local(secret)
        }
        "auth0" => {
            let resource = var("MCP_URL")?;
            let issuer = var("AUTH0_ISSUER")?;
            let owner: [u8; 32] = match (var("AUTH0_SUB"), var("AUTH0_SUB_SHA256")) {
                (Ok(sub), Err(_)) if !sub.trim().is_empty() => {
                    Sha256::digest(sub.as_bytes()).into()
                }
                (Err(_), Ok(digest)) => hex::decode(digest)?
                    .try_into()
                    .map_err(|_| anyhow::anyhow!("Invalid owner digest"))?,
                _ => anyhow::bail!("Set exactly one owner identity"),
            };
            for (url, path) in [(&resource, "/mcp"), (&issuer, "/")] {
                let u = reqwest::Url::parse(url)?;
                ensure!(
                    url == &format!(
                        "https://{}{path}",
                        u.host_str().context("Missing hostname")?
                    ),
                    "Use canonical HTTPS URLs"
                );
            }

            let meta = json!({"resource":resource,"authorization_servers":[issuer],"scopes_supported":[SCOPE],"bearer_methods_supported":["header"]});
            let endpoint = get(move || async move { Json(meta) });
            public = public
                .route(
                    "/.well-known/oauth-protected-resource/mcp",
                    endpoint.clone(),
                )
                .route("/.well-known/oauth-protected-resource", endpoint);
            Auth::Remote(OAuth {
                issuer,
                owner,
                resource,
                client,
                keys: Mutex::new(None),
            })
        }
        _ => anyhow::bail!("Unknown authentication mode"),
    };
    Ok(router
        .layer(middleware::from_fn_with_state(Arc::new(auth), authorize))
        .merge(public))
}

#[cfg(test)]
mod tests {
    use super::*;
    use jsonwebtoken::{EncodingKey, Header, encode};
    use std::time::{SystemTime, UNIX_EPOCH};
    #[tokio::test]
    async fn verify_offline_rsa_claims() {
        // Generate a fresh test key in memory using the development machine's OpenSSL.
        use std::{
            io::Write,
            process::{Command, Stdio},
        };
        let output = Command::new("openssl")
            .args(["genrsa", "2048"])
            .output()
            .unwrap();
        assert!(output.status.success());
        let mut rsa = Command::new("openssl")
            .args(["rsa", "-noout", "-modulus"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        rsa.stdin.take().unwrap().write_all(&output.stdout).unwrap();
        let modulus = String::from_utf8(rsa.wait_with_output().unwrap().stdout).unwrap();
        use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
        let n = URL_SAFE_NO_PAD
            .encode(hex::decode(modulus.trim().strip_prefix("Modulus=").unwrap()).unwrap());
        let keys = serde_json::from_value(
            json!({"keys":[{"kty":"RSA","alg":"RS256","kid":"test","n":n,"e":"AQAB"}]}),
        )
        .unwrap();
        let oauth = OAuth {
            owner: Sha256::digest(b"owner").into(),
            issuer: "https://issuer.invalid/".into(),
            resource: "https://relay.invalid/mcp".into(),
            keys: Mutex::new(Some((Instant::now(), keys))),
            client: reqwest::Client::new(),
        };
        let mut header = Header::new(Algorithm::RS256);
        header.kid = Some("test".into());
        let key = EncodingKey::from_rsa_pem(&output.stdout).unwrap();
        let exp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs()
            + 120;
        let claims = json!({"sub":"owner","aud":oauth.resource,"iss":oauth.issuer,"scope":"openid iphone:control","exp":exp});
        let sign = |claims: &serde_json::Value| encode(&header, claims, &key).unwrap();
        oauth.verify(&sign(&claims)).await.unwrap();
        for field in ["sub", "aud", "iss", "scope", "exp"] {
            let mut bad = claims.clone();
            bad[field] = if field == "exp" {
                json!(0)
            } else {
                json!("wrong")
            };
            assert!(oauth.verify(&sign(&bad)).await.is_err());
        }
        assert!(oauth.verify("invalid").await.is_err());
    }
}
