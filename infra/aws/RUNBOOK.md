# Operator Handover Runbook — AI for E-Commerce

This runbook provides repeatable operator procedures for verifying the containerized stack locally, hardening managed PostgreSQL and Redis, backing up and restoring data, bootstrapping shared ECR repositories and immutable `@sha256:` image publishing via GitHub OIDC, isolating staging from production, deploying AWS topologies, aligning reverse-proxy trust and `/livez`/`/readyz` probes, executing safe rollbacks and zero-downtime secret rotations, triaging production incidents, and running on-premise without AWS lock-in (`INV-01`, `INV-02`, `INV-04`, `INV-08`).

---

## 1. Local Docker Compose Verification

Run from the repository root on any host with Docker Engine and Compose v2 (zero external API keys required; defaults to offline `auto` demo mode with PostgreSQL 16 and Redis 7):

```bash
# 1. Validate compose syntax
docker compose config --quiet

# 2. Build hardened non-root images and launch all 4 services
docker compose up --build -d

# 3. Confirm all containers report healthy
docker compose ps

# 4. Verify backend liveness & readiness (expect cache_backend="redis" and session_backend="postgresql")
curl -fsS http://localhost:8000/livez
curl -fsS http://localhost:8000/readyz

# 5. Verify frontend local liveness and end-to-end backend readiness proxy
curl -fsS http://localhost:3000/api/livez
curl -fsS http://localhost:3000/api/health

# 6. Open http://localhost:3000 in a browser and send a test Arabic or English query

# 7. Clean teardown including temporary local volumes
docker compose down -v
```

To test live external providers locally, create git-ignored `.env` overrides without committing secrets.

---

## 2. AWS Secrets Manager Setup & Managed Data-Store Baseline

Never commit real credentials, connection passwords, signing secrets, invite codes, or provider tokens to Git, Docker layers, or CloudFormation templates (`INV-01`). Provision separate secret namespaces per environment (`commerce-ai/staging/*` and `commerce-ai/production/*`) in the target AWS region (`eu-central-1` for Topology A or `me-central-1` for Topology B) and pass only exact Secret ARNs (matching `[^*?]+`, never wildcards) into CloudFormation parameters:

| Secret Name (`<ENV>` = `staging` or `production`) | Runtime Env Variable | Required? | Description |
|:---|:---|:---|:---|
| `commerce-ai/<ENV>/database-url` | `DATABASE_URL` | Mandatory | Async PostgreSQL TLS connection string (`postgresql+asyncpg://...?ssl=require`) |
| `commerce-ai/<ENV>/redis-url` | `REDIS_URL` | Mandatory | Redis TLS + AUTH connection string (`rediss://:<AUTH>@<HOST>:6379/0`) |
| `commerce-ai/<ENV>/session-signing-secret` | `SESSION_SIGNING_SECRET` | **Mandatory (`>= 32B` in staging & prod)** | HMAC-SHA256 key signing `X-Session-Token` and BFF `commerce_ai_sessions` cookies (`F-02`) |
| `commerce-ai/<ENV>/session-signing-previous-secret` | `SESSION_SIGNING_PREVIOUS_SECRET` | Optional (rotation) | Previous `>= 32B` signing key kept active for 24h during zero-downtime key rotation (`F-24`) |
| `commerce-ai/<ENV>/telemetry-hmac-key` | `TELEMETRY_HMAC_KEY` | Optional (recommended) | Dedicated HMAC key for 32-hex `session_hash` and IP pseudonymization (falls back to domain-separated derivation from `SESSION_SIGNING_SECRET`) |
| `commerce-ai/<ENV>/beta-invite-codes` | `BETA_INVITE_CODES` | **Mandatory when `BETA_ACCESS_ENABLED=true`** | Comma-separated high-entropy (`>= 16`-char) invite codes for closed beta (`F-98`); never prefix with `NEXT_PUBLIC_` |
| `commerce-ai/<ENV>/serper-api-key` | `SERPER_API_KEY` | Mandatory (`CATALOG_MODE=serper`) | Commercial Serper Shopping API key (`SERPER_NUM_RESULTS=10`, `$0.0010`/credit) |
| `commerce-ai/<ENV>/groq-api-key` | `GROQ_API_KEY` | Mandatory (primary LLM) | Primary routed LLM provider key (`groq/openai/gpt-oss-20b`) |
| `commerce-ai/<ENV>/gemini-api-key` | `GEMINI_API_KEY` | Mandatory (fallback LLM) | Secondary fallback LLM provider key (`gemini/gemini-2.5-flash-lite`) |
| `commerce-ai/<ENV>/langfuse-public-key` | `LANGFUSE_PUBLIC_KEY` | Mandatory (`OBSERVABILITY_MODE=langfuse`) | Langfuse observability public identifier |
| `commerce-ai/<ENV>/langfuse-secret-key` | `LANGFUSE_SECRET_KEY` | Mandatory (`OBSERVABILITY_MODE=langfuse`) | Langfuse observability secret token |

Load secret payloads from a mode-`0600` local file outside the repo so credentials never leak into shell history or process argv, then securely remove the temporary file immediately:

```bash
umask 077
# Example: generate a 64-hex-char (64-byte) session signing secret
openssl rand -hex 32 > /tmp/session-signing.secret
aws secretsmanager create-secret \
  --region <REGION> \
  --name commerce-ai/<ENV>/session-signing-secret \
  --secret-string file:///tmp/session-signing.secret
rm -f /tmp/session-signing.secret
```

All IAM execution and instance roles in `infra/aws/**` scope `secretsmanager:GetSecretValue` strictly to explicit Secret ARNs (never wildcard `*` or `?`), optionally adding scoped `kms:Decrypt` when customer-managed KMS encryption (`SecretsKmsKeyArn`) is enabled. Frontend roles receive zero backend provider/DB secrets (receiving only `BetaInviteCodesSecretArn` / beta signing secret when BFF invite gating is enabled).

### 2.1 Managed RDS PostgreSQL & ElastiCache Redis Security Baseline (`F-18`)

Both compute templates connect to externally provisioned managed RDS PostgreSQL 16 and ElastiCache Redis 7 clusters. Enforce every control below before connecting staging or production workloads:

- **Private Network Placement Only**: Deploy RDS and ElastiCache strictly inside private VPC subnets (`PubliclyAccessible: false`); never assign public IPs or allow `0.0.0.0/0` / `::/0` ingress.
- **Explicit Security Group Attachment**:
  - **Topology B (ECS Fargate)**: Allow TCP `5432` (RDS) and TCP `6379` (ElastiCache) inbound **only** from the stack's exported **`BackendSecurityGroupId`** (or attach `DatabaseSecurityGroupId` / `RedisSecurityGroupId` exported by `cloudformation-ecs-waf.yaml`).
  - **Topology A (App Runner)**: Allow TCP `5432` and TCP `6379` inbound **only** from the stack's exported **`BackendVpcConnectorSecurityGroupId`** (never the frontend VPC connector SG).
- **Encryption at Rest (KMS)**: Enable `StorageEncrypted: true` on RDS PostgreSQL (and automated snapshots) and `AtRestEncryptionEnabled: true` on ElastiCache Redis using AWS-managed or customer-managed KMS keys.
- **Encryption in Transit (Mandatory TLS)**:
  - **RDS PostgreSQL**: Set custom DB parameter group `rds.force_ssl=1` and append `?ssl=require` to the `asyncpg` `DATABASE_URL` secret (`postgresql+asyncpg://<USER>:<PASS>@<RDS_ENDPOINT>:5432/commerce_ai?ssl=require`).
  - **ElastiCache Redis**: Enable `TransitEncryptionEnabled: true` + `AuthToken` (or Redis RBAC ACL user) and use the `rediss://` scheme in `REDIS_URL`.

### 2.2 PostgreSQL Backup / PITR Policy, Restore Drill & Redis Loss Guidance (`F-72`)

- **Backup & Recovery Targets**:
  - **Closed Beta**: Automated RDS snapshots with **`7`-day retention**, KMS-encrypted snapshots, Point-in-Time Recovery (PITR) enabled, and **`DeletionProtection=true`** (`RPO <= 5 minutes`, `RTO <= 30 minutes`).
  - **GA / Public Launch**: Increase automated retention to **`35` days** and enable Multi-AZ standby + Alembic migrations (`F-25` in `spec/deferrals.md`).
- **Step-by-Step RDS PITR Restore Drill** *(**`[H]` Pre-Launch Gate**: execute and record 1 staging restore drill in Stage 4.3 before inviting external testers)*:
  ```bash
  # 1. Restore RDS to latest restorable time (or target UTC timestamp) in the SAME private subnets & DB SG
  aws rds restore-db-instance-to-point-in-time \
    --region <REGION> \
    --source-db-instance-identifier commerce-ai-<ENV>-pg \
    --target-db-instance-identifier commerce-ai-<ENV>-pg-restored \
    --use-latest-restorable-time \
    --db-subnet-group-name <PRIVATE_DB_SUBNET_GROUP> \
    --vpc-security-group-ids <DB_SECURITY_GROUP_ID> \
    --no-publicly-accessible \
    --deletion-protection

  # 2. Wait for instance availability and capture new endpoint
  aws rds wait db-instance-available \
    --region <REGION> \
    --db-instance-identifier commerce-ai-<ENV>-pg-restored
  RESTORED_ENDPOINT="$(aws rds describe-db-instances --region <REGION> \
    --db-instance-identifier commerce-ai-<ENV>-pg-restored \
    --query 'DBInstances[0].Endpoint.Address' --output text)"

  # 3. Update DATABASE_URL secret via mode-0600 file (preserving ?ssl=require)
  umask 077
  printf 'postgresql+asyncpg://%s:%s@%s:5432/commerce_ai?ssl=require' \
    "<DB_USER>" "<DB_PASSWORD>" "${RESTORED_ENDPOINT}" > /tmp/database-url.secret
  aws secretsmanager put-secret-value \
    --region <REGION> \
    --secret-id commerce-ai/<ENV>/database-url \
    --secret-string file:///tmp/database-url.secret
  rm -f /tmp/database-url.secret

  # 4. Roll backend tasks/instances so SQLAlchemy picks up the restored endpoint
  # ECS Fargate:
  aws ecs update-service --region <REGION> \
    --cluster commerce-ai-<ENV>-cluster \
    --service commerce-ai-<ENV>-backend \
    --force-new-deployment
  aws ecs wait services-stable --region <REGION> \
    --cluster commerce-ai-<ENV>-cluster \
    --services commerce-ai-<ENV>-backend
  # App Runner alternative:
  # aws apprunner start-deployment --region <REGION> --service-arn <BACKEND_SERVICE_ARN>

  # 5. Verify health and session persistence
  curl -fsS https://<PUBLIC_URL>/api/livez
  curl -fsS https://<PUBLIC_URL>/api/health
  # Confirm backend /readyz reports 200 OK (session_backend="postgresql") from VPC/smoke check
  ```
- **ElastiCache Redis Loss & Spend-Ledger Reset Guidance (`D22`)**:
  - Redis stores ephemeral L1/L2 caches, sliding-window rate limits, daily quotas, feedback bindings, distributed locks, and the daily UTC `SpendLedger`.
  - If Redis becomes unavailable, rate limits and daily quotas fail open to bounded local counters while `SpendLedger` **fails closed** (emitting `spend_ledger_unavailable` and switching traffic to zero-external-call cache-only degraded mode so spend cannot run away).
  - After recreating or failing over Redis: update `commerce-ai/<ENV>/redis-url` if the endpoint changed, force a backend deployment, verify `/readyz` returns `200`, and note that a fresh Redis resets the UTC daily spend counter to `$0.00`—check CloudWatch `SpendUsd` and provider billing dashboards and temporarily lower `DailySpendCapUsd` by already-incurred UTC spend for the rest of that UTC day if significant spend occurred before failover.

---

## 3. Shared ECR Bootstrap, Manual Image Push & GitHub OIDC Release Workflow (`F-65`, `F-69`)

Images are built **once** for `linux/amd64`, pushed with immutable commit-SHA tags to shared environment-agnostic ECR repositories, and promoted strictly by immutable **`@sha256:<64-hex>` digest** across `staging -> production` (compute CFN templates reject `:latest` and mutable tags).

### 3.1 One-Time Shared ECR Bootstrap (`infra/aws/shared/cloudformation-ecr.yaml`)

Deploy the shared ECR stack once per AWS account/region **before** deploying either staging or production compute stacks:

```bash
aws cloudformation validate-template \
  --region <REGION> \
  --template-body file://infra/aws/shared/cloudformation-ecr.yaml

aws cloudformation deploy \
  --region <REGION> \
  --stack-name commerce-ai-shared-ecr \
  --template-file infra/aws/shared/cloudformation-ecr.yaml \
  --parameter-overrides ProjectName=commerce-ai
```

This creates `commerce-ai-backend` and `commerce-ai-frontend` with `ImageTagMutability: IMMUTABLE`, `ScanOnPush: true`, AES-256 encryption, and lifecycle policies pruning untagged manifests (`7d`) and retaining the 20 most recent tagged images.

### 3.2 Manual `linux/amd64` Build, ECR Push & `@sha256:` Digest Capture

Run from the repository root when rehearsing or publishing manually without GitHub Actions:

```bash
export AWS_REGION=<REGION>             # e.g. me-central-1 or eu-central-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export ECR_REGISTRY="${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
export GIT_SHA=$(git rev-parse HEAD)

# 1. Authenticate Docker to Amazon ECR
aws ecr get-login-password --region "${AWS_REGION}" \
  | docker login --username AWS --password-stdin "${ECR_REGISTRY}"

# 2. Build and push immutable linux/amd64 images (--provenance=false keeps direct single-arch manifests)
docker buildx build \
  --platform linux/amd64 \
  --provenance=false \
  -f infra/docker/backend.Dockerfile \
  -t "${ECR_REGISTRY}/commerce-ai-backend:${GIT_SHA}" \
  --push .

docker buildx build \
  --platform linux/amd64 \
  --provenance=false \
  -f infra/docker/frontend.Dockerfile \
  -t "${ECR_REGISTRY}/commerce-ai-frontend:${GIT_SHA}" \
  --push .

# 3. Capture immutable @sha256 digests for build-once staging -> production promotion
BACKEND_DIGEST=$(aws ecr describe-images \
  --region "${AWS_REGION}" \
  --repository-name commerce-ai-backend \
  --image-ids "imageTag=${GIT_SHA}" \
  --query 'imageDetails[0].imageDigest' --output text)

FRONTEND_DIGEST=$(aws ecr describe-images \
  --region "${AWS_REGION}" \
  --repository-name commerce-ai-frontend \
  --image-ids "imageTag=${GIT_SHA}" \
  --query 'imageDetails[0].imageDigest' --output text)

echo "BackendImageUri=${ECR_REGISTRY}/commerce-ai-backend@${BACKEND_DIGEST}"
echo "FrontendImageUri=${ECR_REGISTRY}/commerce-ai-frontend@${FRONTEND_DIGEST}"
```

### 3.3 GitHub Actions OIDC IAM Role & Automated Release Workflow (`.github/workflows/release.yml`)

The offline CI workflow (`.github/workflows/ci.yml`) runs with `permissions: contents: read`, zero cloud credentials, `timeout-minutes` on every job, `persist-credentials: false`, SCA audits (`pip-audit`, `npm audit --omit=dev`), `cfn-lint`, and offline container boot smoke probes (`/livez`, `/readyz`, `/api/livez`).

Automated image publishing lives in **`.github/workflows/release.yml`** (triggered manually via `workflow_dispatch` on `main` or on `v*.*.*` git tags), running inside the protected GitHub **`release`** environment (`environment: release`, with top-level `permissions: { contents: read }`, job-scoped `id-token: write`, `if: github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v')`, `persist-credentials: false`, `timeout-minutes: 25`) and recording immutable `@sha256:` digests in the job summary and `ecr-release-digests` artifact:

1. In GitHub repository **Settings -> Environments**, create a **`release`** environment with **Required reviewers** enabled and **Deployment branches and tags** restricted to `main` and `v*.*.*` tags.
2. Create the GitHub OIDC identity provider in IAM (`https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`).
3. Create IAM role `commerce-ai-github-ecr-push` with an exact `StringEquals` trust policy scoped strictly to `repo:<GITHUB_ORG>/<GITHUB_REPO>:environment:release`:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Principal": {
           "Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
         },
         "Action": "sts:AssumeRoleWithWebIdentity",
         "Condition": {
           "StringEquals": {
             "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
             "token.actions.githubusercontent.com:sub": "repo:<GITHUB_ORG>/<GITHUB_REPO>:environment:release"
           }
         }
       }
     ]
   }
   ```
4. Attach a least-privilege ECR push policy granting `ecr:GetAuthorizationToken` plus repository-scoped `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage`, and `ecr:DescribeImages` on `arn:aws:ecr:<REGION>:<ACCOUNT_ID>:repository/commerce-ai-backend` and `.../commerce-ai-frontend` only.
5. Configure environment/repository secret or variable `AWS_ECR_PUSH_ROLE_ARN` and optional variable `AWS_REGION` in the `release` environment settings.

### 3.4 Staging vs Production Isolation Checklist (`F-73`)

Before promoting any release candidate, verify complete environment separation:

| Isolation Boundary | Staging (`Environment=staging`) | Production (`Environment=production`) |
|:---|:---|:---|
| **CloudFormation Stacks** | `commerce-ai-staging-{ecs\|apprunner}`, `commerce-ai-staging-observability` | `commerce-ai-production-{ecs\|apprunner}`, `commerce-ai-production-observability` |
| **Secrets Manager Prefix** | `commerce-ai/staging/*` (distinct DB, Redis, signing key, invite codes, API keys) | `commerce-ai/production/*` (zero shared credentials with staging) |
| **PostgreSQL & Redis** | Separate RDS database & ElastiCache cluster; Redis prefixes `commerce-ai:staging:*` | Separate RDS database & ElastiCache cluster; Redis prefixes `commerce-ai:production:*` |
| **CloudWatch Namespace & Logs** | `CommerceAI/staging`, `/ecs/commerce-ai-staging-backend` | `CommerceAI/production`, `/ecs/commerce-ai-production-backend` |
| **Langfuse & Structured Logs** | Tagged `environment="staging"`, `release="<APP_RELEASE>"` | Tagged `environment="production"`, `release="<APP_RELEASE>"` |
| **Daily Spend Cap & Invite Codes** | Lower staging cap (e.g., `$2.00/d`) + internal QA invite codes | Closed-beta cap `$5.00/d` + invitee codes (`<= 200` testers) |
| **Container Images** | Shared ECR immutable `@sha256:` digest promoted **unmodified** | Identical `@sha256:` digest verified in staging |

---

## 4. Deploying AWS Topologies

Choose the topology matching your region, cost profile, and compliance requirements. Both topologies enforce:
- **Digest-only immutable image URIs** (`@sha256:<64-hex>`, never `:latest`, `F-65`),
- **Explicit non-auto production modes** (`CATALOG_MODE=serper`, `LLM_MODE=live`, `OBSERVABILITY_MODE=langfuse`, `F-68`),
- **Approved Closed-Beta routing & cost defaults** (`LLM_PRIMARY_MODEL=groq/openai/gpt-oss-20b`, `LLM_FALLBACK_MODEL=gemini/gemini-2.5-flash-lite`, `LLM_TIMEOUT_SECONDS=0.85`, `LLM_FALLBACK_TIMEOUT_SECONDS=0.75`, `SERPER_TIMEOUT_SECONDS=2.2`, `SERPER_NUM_RESULTS=10`, `SERPER_COST_PER_CALL_USD=0.0010`, `EXPLAIN_MODE=template`, `DAILY_SPEND_CAP_USD=5.00`),
- **Closed-Beta invite gate & erasure** (`BETA_ACCESS_ENABLED=true`, `SESSION_SIGNING_SECRET >= 32B`, optional `TELEMETRY_HMAC_KEY`, `DELETE /api/v1/session`).

| Dimension | Topology A — App Runner (`eu-central-1`) | Topology B — ECS Fargate + ALB + WAFv2 (`me-central-1`) |
|:---|:---|:---|
| Primary Goal | Lowest-cost MVP serverless containers (closed-beta `MinSize: 1` / `MaxSize: 5`, GA `2–10`, hard cap `10`) | Enterprise MENA low-latency VPC + edge WAF protection (closed-beta `ServiceMinCapacity: 1` / `ServiceMaxCapacity: 5`, GA `2–10` Multi-AZ, hard cap `10`) |
| Template | `infra/aws/app-runner/cloudformation-apprunner.yaml` | `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` |
| Reference Descriptors | `apprunner-backend.yaml`, `apprunner-frontend.yaml` *(reference templates only)* | `task-definition-backend.json`, `task-definition-frontend.json` *(reference templates only)* |
| Private Backend & Network Isolation | Split `FrontendVpcConnector` & `BackendVpcConnector` + `VPCEndpoint` (`apprunner.requests`) + `VpcIngressConnection` (`F-19`) | Private Internal ALB + 6 least-privilege Security Groups with explicit egress rules (zero `0.0.0.0/0` to backend/DB/Redis) |
| Edge Protection | Regional `AWS::WAFv2::WebACL` (`F-19`) + App Runner TLS + Redis `60 RPM` | Regional `AWS::WAFv2::WebACL` (`/api/` rate limit with `URL_DECODE` -> `NORMALIZE_PATH` -> `LOWERCASE` + Managed Rules) + Redis `60 RPM` |
| Container Hardening | Non-root `10001:10001` + scoped IAM + `/livez` & `/api/livez` | Non-root `10001:10001`, `ReadonlyRootFilesystem: true`, `Drop: ["ALL"]`, `DeploymentCircuitBreaker`, `/livez` & `/api/livez` |

### Topology A — AWS App Runner (`eu-central-1`)

```bash
aws cloudformation validate-template \
  --region eu-central-1 \
  --template-body file://infra/aws/app-runner/cloudformation-apprunner.yaml

aws cloudformation deploy \
  --region eu-central-1 \
  --stack-name commerce-ai-production-apprunner \
  --template-file infra/aws/app-runner/cloudformation-apprunner.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    Environment=production \
    VpcId=<VPC_ID> \
    PrivateSubnetIds=<SUBNET_1>,<SUBNET_2> \
    VpcCidrBlock=<VPC_CIDR> \
    BackendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend@sha256:<BACKEND_DIGEST> \
    FrontendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-frontend@sha256:<FRONTEND_DIGEST> \
    CorsAllowedOrigins=https://<YOUR_DOMAIN> \
    CatalogMode=serper \
    LlmMode=live \
    ObservabilityMode=langfuse \
    BetaAccessEnabled=true \
    DailySpendCapUsd=5.00 \
    SerperNumResults=10 \
    SerperCostPerCallUsd=0.0010 \
    DatabaseUrlSecretArn=<DB_SECRET_ARN> \
    RedisUrlSecretArn=<REDIS_SECRET_ARN> \
    SessionSigningSecretArn=<SESSION_SIGNING_SECRET_ARN> \
    TelemetryHmacKeySecretArn=<TELEMETRY_HMAC_SECRET_ARN> \
    BetaInviteCodesSecretArn=<BETA_INVITE_CODES_SECRET_ARN> \
    SerperApiKeySecretArn=<SERPER_SECRET_ARN> \
    GeminiApiKeySecretArn=<GEMINI_SECRET_ARN> \
    GroqApiKeySecretArn=<GROQ_SECRET_ARN> \
    LangfusePublicKeySecretArn=<LANGFUSE_PUB_ARN> \
    LangfuseSecretKeySecretArn=<LANGFUSE_SEC_ARN>
```

### Topology B — AWS ECS Fargate + ALB + AWS WAFv2 (`me-central-1`)

```bash
aws cloudformation validate-template \
  --region me-central-1 \
  --template-body file://infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml

aws cloudformation deploy \
  --region me-central-1 \
  --stack-name commerce-ai-production-ecs \
  --template-file infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    Environment=production \
    VpcId=<VPC_ID> \
    VpcCidrBlock=<VPC_CIDR> \
    PublicSubnetIds=<PUB_SUBNET_1>,<PUB_SUBNET_2> \
    PrivateSubnetIds=<PRIV_SUBNET_1>,<PRIV_SUBNET_2> \
    CertificateArn=<ACM_CERT_ARN> \
    BackendImageUri=<ACCOUNT_ID>.dkr.ecr.me-central-1.amazonaws.com/commerce-ai-backend@sha256:<BACKEND_DIGEST> \
    FrontendImageUri=<ACCOUNT_ID>.dkr.ecr.me-central-1.amazonaws.com/commerce-ai-frontend@sha256:<FRONTEND_DIGEST> \
    CorsAllowedOrigins=https://<YOUR_DOMAIN> \
    CatalogMode=serper \
    LlmMode=live \
    ObservabilityMode=langfuse \
    BetaAccessEnabled=true \
    DailySpendCapUsd=5.00 \
    SerperNumResults=10 \
    SerperCostPerCallUsd=0.0010 \
    DatabaseUrlSecretArn=<DB_SECRET_ARN> \
    RedisUrlSecretArn=<REDIS_SECRET_ARN> \
    SessionSigningSecretArn=<SESSION_SIGNING_SECRET_ARN> \
    TelemetryHmacKeySecretArn=<TELEMETRY_HMAC_SECRET_ARN> \
    BetaInviteCodesSecretArn=<BETA_INVITE_CODES_SECRET_ARN> \
    SerperApiKeySecretArn=<SERPER_SECRET_ARN> \
    GeminiApiKeySecretArn=<GEMINI_SECRET_ARN> \
    GroqApiKeySecretArn=<GROQ_SECRET_ARN> \
    LangfusePublicKeySecretArn=<LANGFUSE_PUB_ARN> \
    LangfuseSecretKeySecretArn=<LANGFUSE_SEC_ARN>
```

> **Note on Reference Descriptors (`F-83`)**: `infra/aws/ecs-fargate/task-definition-{backend,frontend}.json` and `infra/aws/app-runner/apprunner-{backend,frontend}.yaml` are **reference templates containing placeholder account IDs, ARNs, and digest URIs**. Do **not** register those raw JSON files directly with `aws ecs register-task-definition` without substituting real account IDs, IAM role ARNs, Secrets Manager ARNs, and `@sha256:` image digests; prefer CloudFormation deployments backed by a versioned environment parameter file (never committed with secrets).

---

## 5. Health Probes (`/livez` vs `/readyz`) & Proxy Trust Alignment

### Liveness vs Readiness Probes (`F-75`, `F-82`, `INV-08`)

- **Container & Load Balancer Liveness (`GET/HEAD /livez` on Backend, `GET/HEAD /api/livez` on Frontend)**: Pure process/event-loop health checks with zero external Redis/PostgreSQL I/O so transient datastore outages never trigger container crash-loops (`INV-08`).
- **Dependency Readiness (`GET/HEAD /readyz` on Backend, `GET /api/health` on Frontend)**:
  - Backend `/readyz` performs short-TTL cached checks against PostgreSQL, Redis cache, rate-limiter/quota degradation, fail-closed `SpendLedger` state, and circuit breakers (`200` when ready, `503` when hard dependencies fail).
  - Frontend `/api/health` caches/coalesces backend readiness responses (`5s` TTL), strips internal backend topology fields (`app_env`, `catalog_mode`, `llm_mode`, `cache_backend`, `session_backend`) in production, returns `Cache-Control: no-store`, and sits behind the AWS WAF `/api/` rate-limit rule.
- **Session Erasure (`DELETE /api/v1/session`)**: Authenticated shoppers can erase server-side PostgreSQL sessions via `DELETE /api/v1/session` (rate-limited with `X-Session-Token` verification); the Next.js BFF `POST /api/v1/session-reset` forwards best-effort backend deletion and supports all-markets browser + cookie reset.

### Proxy Trust Alignment (`TRUSTED_PROXY_CIDRS` & `TRUST_PROXY_HEADERS`)

- **Local Development / Docker Compose**:
  - Frontend: `TRUST_PROXY_HEADERS=false`.
  - Backend: `TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128` (`uvicorn` runs with `--no-proxy-headers` so FastAPI middleware validates `X-Forwarded-For` right-to-left against `TRUSTED_PROXY_CIDRS`).
- **Topology A — AWS App Runner (`eu-central-1`)**:
  - Frontend: `TRUST_PROXY_HEADERS=true`, routing via private `VpcIngressConnection` (`BACKEND_API_URL=https://<BACKEND_VPC_INGRESS_DOMAIN>`).
  - Backend: `TRUSTED_PROXY_CIDRS=<VPC_CIDR>,127.0.0.1/32,::1/128`.
- **Topology B — AWS ECS Fargate + ALB (`me-central-1`)**:
  - Frontend: `TRUST_PROXY_HEADERS=true` (forwards rightmost validated `X-Forwarded-For` chain from ALB).
  - Backend: `TRUSTED_PROXY_CIDRS=<VPC_CIDR>` matching the VPC CIDR of the ALB and frontend containers.

**Verification**: Inspect backend CloudWatch JSON logs for `rate_limiter_initialized` (`backend: "redis"`), confirm distinct client IPs receive independent pseudonymized `RATE_LIMIT_RPM` buckets (zero raw IPv4/IPv6 strings in Redis keys, `F-85`), and confirm bursts return HTTP `429` with `Retry-After` and `X-Request-ID`.

---

## 6. Safe Rollback, Secret Rotation & Incident Playbooks

### 6.1 Safe Rollback Procedures (`F-66`, `F-70`)

> **Important**: Never run `aws cloudformation rollback-stack` on a stack in `UPDATE_COMPLETE` state—that CLI command only applies to failed stack transitions (`UPDATE_ROLLBACK_FAILED` / `CREATE_FAILED`) and fails on completed deployments. Always roll back by redeploying the **previous known-good immutable `@sha256:` image digests** for **both** backend and frontend (preserving all active stack parameters!).

- **Topology A (App Runner — Full Stack Digest Rollback)**:
  ```bash
  # Re-run deploy with your saved parameter file/overrides, pinning BOTH image URIs to prior @sha256 digests
  aws cloudformation deploy \
    --region eu-central-1 \
    --stack-name commerce-ai-production-apprunner \
    --template-file infra/aws/app-runner/cloudformation-apprunner.yaml \
    --capabilities CAPABILITY_NAMED_IAM \
    --parameter-overrides file://params-production.json \
      BackendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend@sha256:<PREV_BACKEND_DIGEST> \
      FrontendImageUri=<ACCOUNT_ID>.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-frontend@sha256:<PREV_FRONTEND_DIGEST>

  # Verify post-rollback health
  curl -fsS https://<PUBLIC_URL>/api/livez
  curl -fsS https://<PUBLIC_URL>/api/health
  ```
- **Topology B (ECS Fargate — Fast Service Revision Rollback + CloudFormation Alignment)**:
  ```bash
  # 1. Immediately pin BOTH services to their previous verified task definition revisions
  aws ecs update-service \
    --region me-central-1 \
    --cluster commerce-ai-production-cluster \
    --service commerce-ai-production-backend \
    --task-definition commerce-ai-production-backend:<PREVIOUS_REVISION> \
    --force-new-deployment

  aws ecs update-service \
    --region me-central-1 \
    --cluster commerce-ai-production-cluster \
    --service commerce-ai-production-frontend \
    --task-definition commerce-ai-production-frontend:<PREVIOUS_REVISION> \
    --force-new-deployment

  # 2. Wait for both ECS services to stabilize (ALB deregistration delay = 30s)
  aws ecs wait services-stable \
    --region me-central-1 \
    --cluster commerce-ai-production-cluster \
    --services commerce-ai-production-backend commerce-ai-production-frontend

  # 3. Verify live probes (/livez, /readyz, /api/livez, /api/health)
  curl -fsS https://<PUBLIC_URL>/api/livez
  curl -fsS https://<PUBLIC_URL>/api/health
  # Confirm backend /livez & /readyz return 200 OK via internal health check / CloudWatch logs

  # 4. Follow up with CloudFormation deploy pinning the prior @sha256 digests so IaC state stays in sync
  ```

### 6.2 Secret Rotation Runbook (`F-24`, `F-71`, `F-98`)

Because ECS Fargate and App Runner resolve Secrets Manager values at container startup, **every** secret update MUST be followed by a forced deployment (`aws ecs update-service --force-new-deployment` or `aws apprunner start-deployment`) and `/readyz` + `/api/health` verification:

1. **`SESSION_SIGNING_SECRET` (Zero-Downtime Dual-Key Rotation via `SESSION_SIGNING_PREVIOUS_SECRET`)**:
   - Step 1: Copy the currently active `SESSION_SIGNING_SECRET` value into `commerce-ai/<ENV>/session-signing-previous-secret` (`SESSION_SIGNING_PREVIOUS_SECRET`), ensure `SessionSigningPreviousSecretArn` is wired, and deploy/force-new-deployment.
   - Step 2: Generate a new `>= 32B` CSPRNG secret (`openssl rand -hex 32`), write it to `commerce-ai/<ENV>/session-signing-secret` via a mode-`0600` temp file (`aws secretsmanager put-secret-value`), and trigger `--force-new-deployment` (ECS) or `start-deployment` (App Runner). New sessions sign with the new key while existing `<= 24h` sessions remain valid via `SESSION_SIGNING_PREVIOUS_SECRET`.
   - Step 3: After `>= 24 hours` (`SESSION_TTL_SECONDS`), clear `SESSION_SIGNING_PREVIOUS_SECRET` and force a new deployment so the retired key is removed from memory.
2. **`TELEMETRY_HMAC_KEY`**:
   - Put new `>= 32B` value into `commerce-ai/<ENV>/telemetry-hmac-key` -> force backend deployment -> verify `chat_turn_completed` logs continue emitting 32-hex `session_hash` (note: session/IP hashes rotate cleanly at the deploy boundary).
3. **`BETA_INVITE_CODES` (Add or Revoke Invitees)**:
   - Update comma-separated high-entropy (`>= 16`-char) invite codes in `commerce-ai/<ENV>/beta-invite-codes` -> force deployment on **both** backend and frontend services. Removing a code immediately invalidates existing `commerce_ai_beta_access` cookies minted with that code (cookies embed a keyed HMAC fingerprint of the invite code).
4. **Provider API Keys (`GROQ_API_KEY`, `GEMINI_API_KEY`, `SERPER_API_KEY`, `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`)**:
   - Issue replacement key at provider -> `aws secretsmanager put-secret-value` via mode-`0600` temp file -> force backend deployment -> wait for stability + verify `/readyz` and 1 live smoke turn -> revoke old key at provider.
5. **Database & Redis Credentials (`DATABASE_URL`, `REDIS_URL`)**:
   - Rotate DB/Redis password (prefer dual-user cutover on PostgreSQL or AUTH token rotation window on ElastiCache) -> update secret (`?ssl=require` / `rediss://`) -> force backend deployment -> wait for stability & `/readyz == 200` -> remove old DB user/token.

### 6.3 Incident First-Steps Playbooks & On-Call Ownership (`F-71`, `D22`)

> **`[H]` Pre-Invite Operator Prerequisite**: Replace placeholder on-call contacts below with a real monitored email address and/or PagerDuty/Slack webhook subscribed to `AlertTopic` **before** inviting external closed-beta testers.

| Role | Contact (`[H]` Required Before Invites) | Closed-Beta Ack Target |
|:---|:---|:---|
| Primary On-Call / Project Owner | `<OPERATOR_ONCALL_EMAIL_OR_PAGERDUTY>` *(set before invites — never `example.com`)* | Best-effort `<= 1h` business hours / `<= 4h` off-hours |
| Privacy & Data-Rights Inbox | `<SUPPORT_AND_PRIVACY_EMAIL>` *(wired to `NEXT_PUBLIC_SUPPORT_EMAIL`)* | `<= 24h` acknowledgement (`PDPL` / `DELETE /api/v1/session`) |

**First-Steps Triage by Alarm / Structured Event**:
1. **`SpendLedgerUnavailableAlarm` / `SpendRecordFailedAlarm` (`event = "spend_ledger_unavailable"` or `"spend_record_failed"`, `D22`)**:
   - *Expected behavior*: Backend intentionally enters fail-closed cache-only degraded mode (`0` paid LLM/Serper calls).
   - *First steps*: Check ElastiCache Redis cluster status, memory/evictions, TLS/AUTH secret validity, and SG TCP `6379` rules; query CloudWatch Logs Insights for `spend_ledger_unavailable` / `spend_record_failed`; restore Redis connectivity and verify `/readyz` returns `200` and the fail-closed latch clears automatically.
2. **`Http5xxUnhandledAlarm` (`event = "http_500_unhandled"`)**:
   - *First steps*: Filter CloudWatch logs by `event = "http_500_unhandled"`, correlate `request_id` and `release`, check if triggered within `30 minutes` of a deployment, and execute Section 6.1 rollback immediately if deploy-correlated.
3. **`SseStreamErrorAlarm` (`event = "sse_stream_error"`)**:
   - *First steps*: Filter logs by `event = "sse_stream_error"`, check ALB/App Runner idle timeout & Uvicorn/Node `65s` keep-alive alignment, confirm client surfaces honest retry banner (`F-55` — no hidden retry amplification), and inspect backend container CPU/memory saturation.
4. **`CircuitBreakerOpenAlarm` (`event = "circuit_breaker_transition"` with `to_state = "open"`)**:
   - *First steps*: Inspect `provider` (`groq`, `gemini`, or `serper`) in logs (covers both `/chat` and `/search`). For `groq` or `gemini`, confirm automatic failover to the healthy LLM or rule fallback; check provider status pages, RPM/TPM rate limits (`429`), and API key billing caps. For `serper`, confirm cache-hit traffic still serves verified L1/L2 cards and check Serper credit balance.
5. **`PricingFallbackUsedAlarm` (`event = "pricing_fallback_used"`)**:
   - *First steps*: Inspect `llm_model` in logs; verify whether an operator overrode `LLM_PRIMARY_MODEL` / `LLM_FALLBACK_MODEL` to a model not listed in `backend/src/commerce_ai/domain/pricing.py`; revert the env override or add exact published GA pricing rates.
6. **PostgreSQL Degradation or WAF Spike**:
   - Check RDS CPU/connections/storage and `/readyz` (`session_backend`); verify in-memory session fallback holds (`INV-08`). For WAF spikes, inspect blocked counts on `/api/` rate rule and Managed Rule groups, and rotate `BETA_INVITE_CODES` if an invite code leaked.

---

## 7. Cost Monitoring, TCO & Guardrails (Langfuse + CloudWatch + AWS Budgets)

- **LLM & Search Unit Economics (Langfuse + CloudWatch)**:
  - Default Closed-Beta routing (`groq/openai/gpt-oss-20b` primary + `gemini/gemini-2.5-flash-lite` fallback + `EXPLAIN_MODE=template` + `SERPER_NUM_RESULTS=10` at `$0.0010`/credit) holds uncached turn unit cost at `~$0.00109–$0.00116 <= $0.002` (`INV-04`, `<= 2` LLM calls/turn).
  - Set `LANGFUSE_SAMPLE_RATE=1.0` in closed beta (`0.1` for GA scale; errors, degraded turns, and feedback remain traced at `100%`).
- **Infrastructure, Spend Cap & AWS Budgets (`F-62`, `F-63`)**:
  - App Runner (`AutoScalingMinSize=1`, `AutoScalingMaxSize=5`, `AutoScalingMaxConcurrency=100`; `MaxValue: 10`) and ECS Fargate (`ServiceMinCapacity=1`, `ServiceMaxCapacity=5`, `CpuTargetUtilization=60`, `AlbRequestsPerTarget=1200`; `MaxValue: 10`) cap compute scaling.
  - Note on spend alarm window (`F-62`): CloudWatch `DailySpendHighAlarm` and Dashboard Widget 6 evaluate a rolling `86400s` (24-hour) sum against `DailySpendCapUsd`, whereas `RedisSpendLedger` resets at `00:00 UTC`; keep `DailySpendCapUsd` synchronized across compute and observability stacks.
  - Enable `EnableMonthlyAwsBudget=true` (and set `MonthlyBudgetLimitUsd`) in `cloudformation-observability.yaml` and configure external billing ceilings on Groq, Google Gemini, and Serper.dev before external invites.
  - Monitor `AWS WAFv2` metrics and CloudWatch Logs Insights for HTTP `429` bursts and `spend_ledger_unavailable` / breaker warnings (`INV-08`).

---

## 8. On-Premise & Private Cloud Portability (`F-83`)

Per `INV-02`, zero domain, ranking, or agent modules import proprietary AWS SDKs. The exact same Docker images built from `infra/docker/backend.Dockerfile` and `infra/docker/frontend.Dockerfile` run unmodified on enterprise on-premise infrastructure:

- **Orchestrators**: Deploy to `kubeadm`, `Rancher`, `OpenShift`, or single-host Docker Compose/Podman using the same environment variables (`DATABASE_URL`, `REDIS_URL`, `SESSION_SIGNING_SECRET`, `BACKEND_API_URL`, `TRUSTED_PROXY_CIDRS`, `TRUST_PROXY_HEADERS`).
- **Private Data & Self-Hosted LLMs (`F-83`)**: Point `DATABASE_URL` and `REDIS_URL` to internal enterprise clusters without code edits. For LLM providers, `backend/src/commerce_ai/adapters/llm/factory.py` currently routes `groq/*`, `gemini/*`, and `openai/*` endpoints; connecting a self-hosted OpenAI-compatible inference server (`vLLM` or `Ollama`) requires adding a configurable custom `base_url` / provider entry strictly inside `backend/src/commerce_ai/adapters/llm/` (zero changes to `domain/`, `agent/`, or `api/` per `INV-02`).

---

## 9. Observability Stack Deployment (CloudWatch Dashboards, Alarms & SNS)

Deploy the zero-IAM observability stack (`infra/aws/observability/cloudformation-observability.yaml`) in the same AWS region as your backend logs (`eu-central-1` for App Runner or `me-central-1` for ECS Fargate):

1. **Validate the template pre-deploy**:
   ```bash
   aws cloudformation validate-template \
     --template-body file://infra/aws/observability/cloudformation-observability.yaml
   ```
2. **Deploy against the environment-aligned backend CloudWatch Log Group (`F-66`, `F-73`)**:
   ```bash
   # ECS Fargate example (for App Runner, override BackendLogGroupName with
   # /aws/apprunner/commerce-ai-production-backend/<SERVICE_ID>/application)
   aws cloudformation deploy \
     --region me-central-1 \
     --stack-name commerce-ai-production-observability \
     --template-file infra/aws/observability/cloudformation-observability.yaml \
     --parameter-overrides \
       ProjectName=commerce-ai \
       Environment=production \
       BackendLogGroupName=/ecs/commerce-ai-production-backend \
       DailySpendCapUsd=5.0 \
       MinTurnsForRatioAlarms=5 \
       AlarmEmail=<OPERATOR_ALERT_EMAIL>
   ```
   Confirm the SNS email subscription on `AlertTopic` delivered to `<OPERATOR_ALERT_EMAIL>` (or leave `AlarmEmail=""` and attach Slack/PagerDuty HTTPS endpoints; pass optional `AlertTopicKmsKeyId` for SNS KMS encryption and `EnableMonthlyAwsBudget=true` / `MonthlyBudgetLimitUsd` for monthly AWS billing alerts). `MetricNamespace` derives automatically as `CommerceAI/${Environment}` (`CommerceAI/staging` vs `CommerceAI/production`).
3. **Dashboard Widgets (`OperationsDashboard`)**:
   - Chat Turns / min; P50/P95 Latency (plus Cache-Hit vs Cache-Miss latency split); Catalog Cache Hit Rate % (L1 vs L2 vs Miss); Intent Tier Mix (`tier0` / `tier1` / `rule_fallback` / `guardrail`); LLM Primary vs Fallback Rate %; Daily Spend % of Cap & 24h Cumulative USD (dual Y-axes); Degraded Response Rate %; Off-Topic & Refusal Counts; Circuit Breaker Open Events (`circuit_breaker_transition` across `/chat` + `/search`); Thumbs Up vs Down Feedback (dual Y-axes); Spend-Ledger & Pricing Health (`spend_ledger_unavailable`, `spend_record_failed`, `pricing_fallback_used`); plus HTTP 5xx / SSE Stream Error and Token (`cached_input_tokens`, `reasoning_tokens`) visibility.
4. **Configured Alarms (`TreatMissingData: notBreaching`, wired to `AlertTopic`)**:
   - `LatencyP95HighAlarm`: P95 turn latency `> 3000 ms` across 2 consecutive 5-minute windows.
   - `DegradedRateHighAlarm`: Degraded turn rate `> 5%` over 15 minutes (volume-guarded by `MinTurnsForRatioAlarms`, default `5` for closed beta).
   - `CacheHitRatioLowAlarm`: L1+L2 catalog cache hit ratio `< 40%` over 1 hour (volume-guarded).
   - `DailySpendHighAlarm`: Rolling 24h USD spend `> 80%` of `DailySpendCapUsd`.
   - `CircuitBreakerOpenAlarm`: Any provider transitions to `OPEN` (`event = "circuit_breaker_transition"`, `to_state = "open"`, `>= 1` in `60s`).
   - `SpendLedgerUnavailableAlarm`: `spend_ledger_unavailable >= 1` in `300s` (`D22` fail-closed outage).
   - `SpendRecordFailedAlarm`: `spend_record_failed >= 1` in `300s` (`D22` latch active).
   - `PricingFallbackUsedAlarm`: `pricing_fallback_used >= 1` in `300s`.
   - `Http5xxUnhandledAlarm` / `SseStreamErrorAlarm`: Unhandled HTTP 500 (`http_500_unhandled`) or SSE mid-stream crashes (`sse_stream_error`).
   - `RollbackTriggerLatencyAlarm`: Rollback trigger when P95 latency `> 4000 ms` within 5 minutes.
   - `RollbackTriggerDegradedAlarm`: Rollback trigger when degraded rate `> 10%` within 5 minutes.

---

## 10. Gradual Rollout & Post-Deploy Rollback Criteria

- **Gradual Rollout**:
  - Publish images once via `.github/workflows/release.yml` (or Section 3.2) to capture immutable `@sha256:` digests.
  - Deploy the exact `@sha256:` digests to `staging`, confirm `/livez`, `/readyz`, `/api/livez`, `/api/health`, invite gate, SSE streaming, `DELETE /api/v1/session`, and green `CommerceAI/staging` metrics.
  - Promote the **identical** `@sha256:` digests to `production` and watch `OperationsDashboard` closely for the first **30 minutes**.
- **Automatic Operator Rollback Trigger (within 30 minutes of deploy)**:
  - Roll back **immediately** if `RollbackTriggerLatencyAlarm` (**P95 > 4s**), `RollbackTriggerDegradedAlarm` (**degraded rate > 10%**), or sustained `http_500_unhandled` / `sse_stream_error` alarms fire within 30 minutes of deployment:
    - **App Runner (`eu-central-1`)**: redeploy both prior `@sha256:` digests via `aws cloudformation deploy` preserving all stack parameters (Section 6.1).
    - **ECS Fargate (`me-central-1`)**: roll back both `commerce-ai-production-backend:<PREVIOUS_REVISION>` and `commerce-ai-production-frontend:<PREVIOUS_REVISION>` via `aws ecs update-service --force-new-deployment`, wait for `services-stable`, and verify `/livez`, `/readyz`, and `/api/livez` (Section 6.1).

---

## 11. Weekly Live Eval Gate (`.github/workflows/live-evals.yml`)

- Runs automatically every **Monday (`06:00 UTC`)** or manually via GitHub Actions **`workflow_dispatch`** (`max_cases` `18–20` or `4–20` with `allow_subset=true`; `max_cost_usd` default `0.50`, hard-clamped `<= 2.00`; optional `allow_missing_fallback=true` on manual runs only).
- **Fail-Loud Secret Policy (`F-39`)**: Scheduled Monday runs require `SERPER_API_KEY`, `GEMINI_API_KEY`, and `GROQ_API_KEY` and **fail loud (`exit 1`)** if any required secret is absent (never passing green via a silent skip).
- **Scheduled Failure Alerting (`F-74`)**: If a scheduled Monday run fails, the `notify-scheduled-failure` job automatically opens or comments on a labeled GitHub Issue (`live-eval-failure`) via `actions/github-script` (`permissions: { issues: write }` scoped solely to the notification job).
- **Production-Parity Pinning (`F-57`, `F-103`)**: Pins `CATALOG_MODE=serper`, `LLM_MODE=live`, `EXPLAIN_MODE=template`, `LLM_PRIMARY_MODEL=groq/openai/gpt-oss-20b`, `LLM_FALLBACK_MODEL=gemini/gemini-2.5-flash-lite`, `LLM_TIMEOUT_SECONDS=0.85`, `LLM_FALLBACK_TIMEOUT_SECONDS=0.75`, `SERPER_TIMEOUT_SECONDS=2.2`, `SERPER_NUM_RESULTS=10`, and `SERPER_COST_PER_CALL_USD=0.0010`.
- Uploads `weekly-live-eval-report` JSON + Markdown artifacts (`30d` retention) stamped with `PROMPT_VERSION`, `SCORING_VERSION`, `catalog_version`, per-provider pass rates (`>= 90%`), `hallucination_rate == 0`, `anti_accessory_compliance_rate == 100%`, `safety_compliance_rate == 100%`, and `max_llm_calls_per_turn <= 2`.

---

## 12. Weekly Thumbs-Down Review Loop (Langfuse + CloudWatch Logs Insights)

Every Monday alongside live evals, review negative shopper feedback from the prior 7 days and promote validated edge cases into `backend/tests/evals/golden_dataset.json`:

1. **Query Langfuse**: filter traces where `score.name = "user_feedback"` and `value = 0` (`rating = "down"`) to inspect prompt version, scoring version, intent classification, retrieved offers, reasoning/cached tokens, and model latency/fallback state (all traces use 32-hex keyed HMAC `sessionId` derived via `TELEMETRY_HMAC_KEY` — zero raw session tokens or client IPs).
2. **Correlate via CloudWatch Logs Insights** on `BackendLogGroupName` (`/ecs/commerce-ai-production-backend`):
   ```sql
   fields @timestamp, request_id, session_hash, rating
   | filter event = "feedback_recorded" and rating = "down"
   | sort @timestamp desc
   | limit 100
   ```
   Then join `request_id` against `event = "chat_turn_completed"` to inspect `tier`, `llm_model`, `llm_provider`, `cache_layer`, `degraded_reason`, and `scope`.
3. **Curate New Golden Cases**: anonymize the shopping pattern, add a deterministic test scenario to `backend/tests/evals/golden_dataset.json`, and verify CI golden evals stay green before merging.

---

## 13. Sale-Day Playbook

Follow this timed checklist before, during, and after major promotional events (White Friday / Ramadan / 11.11 spikes targeting GA `120 req/s`; Closed Beta staging rehearsal targets `10–20 req/s`):

### T-7 Days — Provider Quotas & Spend Cap
- **Groq, Gemini & Serper Quota Pre-Booking**: Request temporary RPM/TPM and QPS ceiling increases with Groq (`groq/openai/gpt-oss-20b` primary), Google Gemini (`gemini/gemini-2.5-flash-lite` fallback), and Serper.dev (`num=10`, `$0.0010`/credit) matching projected peak cache-miss volume.
- **Daily Spend Cap Review & Observability Sync (`F-81`)**: Review `DAILY_SPEND_CAP_USD` (closed-beta default `$5.00`, GA `$40.00`) against expected cold-miss volume and **always update `DailySpendCapUsd` on BOTH the compute stack AND `commerce-ai-production-observability`** so `DailySpendHighAlarm` (`> 80%`) matches runtime enforcement.

### T-1 Day — Capacity Profile & Load Test (`F-60`)
- **Switch to GA Capacity Profile** (`99.9%` Multi-AZ target; closed-beta default stays `1..5` for `99.5%`) — always pass your full parameter file/overrides alongside scaling overrides so no existing stack parameters reset (`F-70`):
  - **Topology A (App Runner, `eu-central-1`)**:
    ```text
    AutoScalingMinSize=2 AutoScalingMaxSize=10 AutoScalingMaxConcurrency=80
    ```
  - **Topology B (ECS Fargate, `me-central-1`)** — ensure `PrivateSubnetIds` span `>= 2` AZs:
    ```text
    ServiceMinCapacity=2 ServiceMaxCapacity=10 CpuTargetUtilization=60 AlbRequestsPerTarget=1200
    ```
- **Run Offline Mock-Provider Load Test** (`loadtest/locustfile.py` relative to `--directory backend`, `F-60`):
  ```bash
  # Terminal 1: backend with mock providers & load-test limit overrides (never production defaults)
  CATALOG_MODE=seed LLM_MODE=fake OBSERVABILITY_MODE=noop BETA_ACCESS_ENABLED=false \
    RATE_LIMIT_RPM=0 DAILY_SESSION_QUOTA=0 DAILY_IP_QUOTA=0 \
    uv run --directory backend uvicorn commerce_ai.main:app --host 127.0.0.1 --port 8000

  # Terminal 2: install isolated loadtest group locally and run Closed-Beta (10-20 RPS) or GA (120 RPS) profile
  uv sync --directory backend --group loadtest

  # Closed-Beta staging target (10-20 req/s)
  uv run --directory backend locust -f loadtest/locustfile.py --headless -u 10 -r 5 -t 30s --host http://127.0.0.1:8000
  uv run --directory backend locust -f loadtest/locustfile.py --headless -u 20 -r 5 -t 60s --host http://127.0.0.1:8000

  # GA sale-peak target (120 req/s on dedicated load-generation hardware)
  uv run --directory backend locust -f loadtest/locustfile.py --headless -u 120 -r 20 -t 60s --host http://127.0.0.1:8000
  ```

### T-30 Minutes — Enable `SALE_MODE` (`F-70`, `F-81`)
- Redeploy the current immutable `@sha256:` image digests using your **full environment parameter file/overrides** with `SaleMode=true` (`SALE_MODE=true`), shortening L1/L2 catalog freshness TTL from `1800s` (30 min) to `600s` (10 min) without resetting any existing parameters:
  - **App Runner**: `aws cloudformation deploy --region eu-central-1 --stack-name commerce-ai-production-apprunner --template-file infra/aws/app-runner/cloudformation-apprunner.yaml --capabilities CAPABILITY_NAMED_IAM --parameter-overrides file://params-production.json SaleMode=true DailySpendCapUsd=<SALE_CAP>`
  - **ECS Fargate**: `aws cloudformation deploy --region me-central-1 --stack-name commerce-ai-production-ecs --template-file infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml --capabilities CAPABILITY_NAMED_IAM --parameter-overrides file://params-production.json SaleMode=true DailySpendCapUsd=<SALE_CAP>`
  - **Observability Sync (`F-81`)**: `aws cloudformation deploy --region <REGION> --stack-name commerce-ai-production-observability --template-file infra/aws/observability/cloudformation-observability.yaml --parameter-overrides file://params-observability-production.json DailySpendCapUsd=<SALE_CAP>`

### T-15 Minutes — Pre-Warm L1 Catalog Cache Inside the VPC (`F-27`, `F-59`)
- Always inspect the dry-run plan first (zero network/Redis calls), then run `--execute` from inside the VPC via ECS `run-task` or ephemeral AWS Secrets Manager injection (**never store persistent plaintext `--env-file` secret files on disk, `INV-01` / `F-27`**). `warm_cache.py` checks the daily spend cap before each miss, bills exact `billable_credits` (including failed credits), emits `spend_recorded` JSON logs, and supports `--refresh-within` (`F-59`):
  ```bash
  # 1. Dry-run preview (local or VPC — zero network calls)
  uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 20

  # 2. ECS Fargate (recommended): run inside private VPC subnets pulling secrets directly via ECS Task Execution Role
  aws ecs run-task \
    --region me-central-1 \
    --cluster commerce-ai-production-cluster \
    --task-definition commerce-ai-production-backend \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[<PRIV_SUBNET_1>,<PRIV_SUBNET_2>],securityGroups=[<BACKEND_SG_ID>],assignPublicIp=DISABLED}" \
    --overrides '{"containerOverrides":[{"name":"backend","command":["python","-m","commerce_ai.ops.warm_cache","--market","all","--top","20","--refresh-within","180","--execute"]}]}'

  # 3. App Runner (or VPC admin task without persistent secret files on disk):
  # Run a one-shot ECS Fargate task in the same VPC OR fetch secrets ephemerally in memory via
  # AWS Secrets Manager (zero plaintext .env files on disk) and pass via process environment:
  SERPER_API_KEY="$(aws secretsmanager get-secret-value --region eu-central-1 --secret-id commerce-ai/production/serper-api-key --query SecretString --output text)" \
  REDIS_URL="$(aws secretsmanager get-secret-value --region eu-central-1 --secret-id commerce-ai/production/redis-url --query SecretString --output text)" \
  docker run --rm -e APP_ENV=production -e CATALOG_MODE=serper -e SALE_MODE=true \
    -e SERPER_NUM_RESULTS=10 -e SERPER_COST_PER_CALL_USD=0.0010 \
    -e SERPER_API_KEY -e REDIS_URL \
    <BACKEND_IMAGE_URI_AT_SHA256> \
    python -m commerce_ai.ops.warm_cache --market all --top 20 --refresh-within 180 --execute
  ```
- **Re-Warm Cadence (`F-59`)**: During the first hour of the sale, re-run with `--refresh-within 180 --execute` every `7–8 minutes` (shorter than the `600s` `SALE_MODE` effective TTL) so keys approaching expiration refresh proactively without waiting for cold expiry.

### During Sale — Live Monitoring & Rollback
- Watch `OperationsDashboard` (`§9`) and SNS `AlertTopic` alarms (`LatencyP95HighAlarm`, `CacheHitRatioLowAlarm`, `DailySpendHighAlarm`, `CircuitBreakerOpenAlarm`, `SpendLedgerUnavailableAlarm`, `Http5xxUnhandledAlarm`, `SseStreamErrorAlarm`).
- Verify startup logs in CloudWatch Logs Insights confirm `event = "distributed_lock_initialized"` with `backend = "redis"` and watch for fail-open lock warnings.
- If `RollbackTriggerLatencyAlarm` (**P95 > 4s**) or `RollbackTriggerDegradedAlarm` (**degraded rate > 10%**) fires, execute **Section 6.1** and **Section 10** immediately.

### Post-Sale — Revert to Normal Profile
1. Redeploy with your full parameter file/overrides setting `SaleMode=false` (`1800s` normal TTL).
2. Revert autoscaling overrides back to the baseline profile (`AutoScalingMinSize=1 AutoScalingMaxSize=5 AutoScalingMaxConcurrency=100` on App Runner; `ServiceMinCapacity=1 ServiceMaxCapacity=5` on ECS).
3. Restore standard `DailySpendCapUsd` across **both** the compute stack and `commerce-ai-production-observability`, and review Langfuse cost/latency traces.
