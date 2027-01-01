//! Ordinary alert. No task text.
use anyhow::{Result, ensure};
use jsonwebtoken::{Algorithm, EncodingKey, Header, encode};
use serde_json::json;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub fn valid_token(token: &str) -> bool {
    (32..=512).contains(&token.len())
        && token.len().is_multiple_of(2)
        && token.bytes().all(|x| x.is_ascii_hexdigit())
}
pub struct Apns {
    registration: std::path::PathBuf,
    key: EncodingKey,
    header: Header,
    team: String,
    topic: String,
    endpoint: String,

    cached: Option<(u64, String)>,
}

impl Apns {
    pub fn new(
        team: String,
        key_id: String,
        topic: String,
        environment: &str,
        pem: &str,
        registration: std::path::PathBuf,
    ) -> Result<Self> {
        for id in [&team, &key_id] {
            ensure!(
                id.len() == 10
                    && id
                        .bytes()
                        .all(|x| x.is_ascii_uppercase() || x.is_ascii_digit()),
                "Invalid Apple Team ID or APNs key ID"
            );
        }
        ensure!(
            topic.contains('.')
                && topic.len() <= 255
                && topic.split('.').all(|p| !p.is_empty()
                    && p.bytes()
                        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))),
            "Invalid APNs topic"
        );
        let host = match environment {
            "sandbox" => "api.sandbox.push.apple.com",
            "production" => "api.push.apple.com",
            _ => anyhow::bail!("APNS_ENV must be sandbox or production"),
        };
        let mut header = Header::new(Algorithm::ES256);
        header.kid = Some(key_id);
        let key = EncodingKey::from_ec_pem(pem.as_bytes())
            .map_err(|_| anyhow::anyhow!("Invalid APNs signing key"))?;
        Ok(Self {
            key,
            header,
            team,
            topic,
            registration,
            endpoint: format!("https://{host}/3/device/"),

            cached: None,
        })
    }

    fn request(
        &mut self,
        client: &reqwest::Client,
        token: &str,
        now: u64,
        body: String,
        expiry: u64,
    ) -> Result<reqwest::RequestBuilder> {
        ensure!(valid_token(token), "Invalid APNs token");
        if self
            .cached
            .as_ref()
            .is_none_or(|(iat, _)| now < *iat || now - iat >= 3000)
        {
            let jwt = encode(&self.header, &json!({"iss":self.team,"iat":now}), &self.key)?;
            self.cached = Some((now, jwt));
        }
        Ok(client
            .post(format!("{}{token}", self.endpoint))
            .version(reqwest::Version::HTTP_2)
            .bearer_auth(&self.cached.as_ref().unwrap().1)
            .header("apns-topic", &self.topic)
            .header("apns-push-type", "alert")
            .header("apns-priority", "10")
            .header("apns-expiration", expiry.to_string())
            .header("apns-collapse-id", "iphone-control-start")
            .header("content-type", "application/json")
            .body(body)
            .timeout(Duration::from_secs(5)))
    }

    pub async fn send(&mut self, client: &reqwest::Client, body: String, expiry: u64) -> bool {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let Some(data) = std::fs::read(&self.registration)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
        else {
            return false;
        };
        let Ok(request) = self.request(
            client,
            data["token"].as_str().unwrap_or(""),
            now,
            body,
            expiry,
        ) else {
            return false;
        };
        // Request errors contain a device token in the URL. Log only the status.
        if let Ok(response) = request.send().await {
            tracing::info!(status = response.status().as_u16(), "APNs response");
            return response.status() == reqwest::StatusCode::OK;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Command;

    #[test]
    fn builds_fixed_apple_request_and_refreshes_after_fifty_minutes() -> Result<()> {
        let key = Command::new("openssl")
            .args([
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
            ])
            .output()?;
        ensure!(key.status.success(), "Test key generation failed");
        let pem = String::from_utf8(key.stdout)?;
        let new = |env: &str| {
            Apns::new(
                "ABCDEFGHIJ".into(),
                "0123456789".into(),
                "dev.example.control".into(),
                env,
                &pem,
                "unused".into(),
            )
        };
        let token = "af".repeat(32);
        assert!(new("staging").is_err());
        assert!(!valid_token("bad token"));
        let mut provider = new("sandbox")?;
        let client = reqwest::Client::new();
        let req = provider
            .request(&client, &token, 10000, "{}".into(), 10120)?
            .build()?;
        assert_eq!(req.version(), reqwest::Version::HTTP_2);
        assert_eq!(req.url().host_str(), Some("api.sandbox.push.apple.com"));
        assert_eq!(req.headers()["apns-push-type"], "alert");
        assert_eq!(req.headers()["apns-topic"], "dev.example.control");
        assert_eq!(req.headers()["apns-expiration"], "10120");
        assert!(req.headers()["authorization"].is_sensitive());
        let header = jsonwebtoken::decode_header(&req.headers()["authorization"].to_str()?[7..])?;
        assert_eq!(header.alg, Algorithm::ES256);
        assert_eq!(header.kid.as_deref(), Some("0123456789"));
        let next = provider
            .request(&client, &token, 12999, "{}".into(), 10120)?
            .build()?;
        assert!(req.headers()["authorization"] == next.headers()["authorization"]);
        let later = provider
            .request(&client, &token, 13000, "{}".into(), 10120)?
            .build()?;
        assert!(req.headers()["authorization"] != later.headers()["authorization"]);
        Ok(())
    }
}
