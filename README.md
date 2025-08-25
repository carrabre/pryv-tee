# 🐍 Pryv TEE Enclave

A Gunicorn-wrapped Flask application.

## 📁 Project Structure

```

project/
│
├── app.py                # ...
├── requirements.txt      # ...
└── README.md             # ...

```

## 🛠️ Local setup

### 1. Create a Virtual Environment

```bash
python -m venv venv
```

### 2. Activate the Virtual Environment

* **macOS/Linux**

  ```bash
  source venv/bin/activate
  ```

* **Windows (CMD)**

  ```cmd
  venv\Scripts\activate
  ```

* **Windows (PowerShell)**

  ```powershell
  .\venv\Scripts\Activate.ps1
  ```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Run the Application

```bash
flask run --debug
```

Visit [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser.

### 🛑 Deactivate the Virtual Environment

```bash
deactivate
```

## 🦪 Deploying to Oyster CVM

### 1. Build the Docker image

The image should be built for ARM, not AMD. Otherwise, in `oyster-cvm deploy` provide argument for AMD (`--arch amd64`) and choose AWS instance with correct architecture (`--instance-type <aws_instance>`).

* **macOS/Linux (on ARM-based machines)**

  ```bash
  docker build -t <docker_user>/<repository>:arm64 --push .
  ```

* **Windows (on AMD-based machines)**

  ```cmd
  docker buildx build --platform linux/arm64 -t <docker_user>/<repository>:arm64 --push .
  ```

### 2. Deploy via Oyster CVM CLI Tool

* **For a set amount of time**

    ```bash
    oyster-cvm deploy --instance-type r6g.xlarge --region us-east-1 --wallet-private-key <wallet_private_key> --duration-in-minutes <minutes> --docker-compose docker-compose.yml --init-params "Caddyfile:0:0:file:./Caddyfile" --init-params ".env.caddy:0:0:file:./.env.caddy" --init-params ".env:1:1:file:./.env"
    ```

* **Debug mode** *⚠️ .env file contents do not get encrypted*

    ```bash
    oyster-cvm deploy --instance-type r6g.xlarge --region us-east-1 --wallet-private-key <wallet_private_key> --duration-in-minutes <minutes> --docker-compose docker-compose.yml --init-params "Caddyfile:0:0:file:./Caddyfile" --init-params ".env.caddy:0:0:file:./.env.caddy" --init-params ".env:1:0:file:./.env" --debug
    ```

Check active deployments:

```bash
oyster-cvm list --address <wallet_address>
```

ℹ️ Deployment usually takes 15 minutes: initial stage, docker image building stage, IP acquire stage. May take even longer if there are any network issues while downloading python packages. It may be wise to deploy with debug mode enabled for transparency, however, then the .env contents are unencrypted.

### 3. Get HTTPS Link

Get subdomain:

```bash
curl -X GET https://getmysubdomain.hostedapp.work/subdomain/<ip>
```

Complete link: `https://<subdomain>.hostedapp.work`

### 4. Update Environment Variables

* **Vercel**
  * Update `NEXT_PUBLIC_TEE_ENCLAVE_URL` (production variable)
  * Redeploy latest production deployment for environment variables to be applied (opt in using build cache)

* **Stripe**
  * Update production webhook URL

### 5. Top Up Deployed Instance

See: https://docs.marlin.org/oyster/build-cvm/tutorials/deposit#deposit-funds

## 🚧 Development CLI Commands

### Run the image locally
```bash
docker run --rm --init -p 5000:5000 --env-file .env <user>/<repository>:<tag>
```

### Enable debug mode
```bash
oyster-cvm update --wallet-private-key <wallet_private_key> --debug true --job-id <job_id>
```

### Stream logs (requires debug mode to be enabled)
```bash
oyster-cvm logs --start-from 0 --ip <ip>
```

### Verify enclave image
```bash
oyster-cvm verify --enclave-ip <ip> --image-id <image_id>
```

### Shutdown enclave
```bash
oyster-cvm stop --wallet-private-key <wallet_private_key> --job-id <job_id>
```

### Available AWS Regions
+ `us-east-1` – US East (N. Virginia)
+ `us-east-2` – US East (Ohio)
+ `us-west-1` – US West (N. California)
+ `us-west-2` – US West (Oregon)
+ `ca-central-1` – Canada (Central)

### Info
For more information follow the guide: https://docs.marlin.org/oyster/build-cvm/tutorials/setup
