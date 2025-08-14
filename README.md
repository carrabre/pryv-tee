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

### 1. Build a Docker image

* **macOS/Linux**

  ```bash
  docker build -t <docker_user>/<image_name>:arm64 --push .
  ```

* **Windows (CMD)**

  ```cmd
  docker buildx build --platform linux/arm64 -t <docker_user>/<image_name>:arm64 --push .
  ```

### 2. Deploy via Oyster CVM CLI Tool

* **For a set amount of time**

    ```bash
    oyster-cvm deploy --instance-type r6g.xlarge --wallet-private-key <wallet_private_key> --duration-in-minutes <minutes> --docker-compose docker-compose.yml --init-params "Caddyfile:0:0:file:./Caddyfile" --init-params ".env.caddy:0:0:file:./.env.caddy" --init-params ".env:1:1:file:./.env"
    ```

* **Debug mode** *⚠️ .env file contents do not get encrypted*

    ```bash
    oyster-cvm deploy --instance-type r6g.xlarge --wallet-private-key <wallet_private_key> --duration-in-minutes <minutes> --docker-compose docker-compose.yml --init-params "Caddyfile:0:0:file:./Caddyfile" --init-params ".env.caddy:0:0:file:./.env.caddy" --init-params ".env:1:0:file:./.env" --debug
    ```

### 3. Check Deployment

#### List active jobs
```bash
oyster-cvm list --address <wallet_address>
```

#### Verify enclave image
```bash
oyster-cvm verify --enclave-ip <ip> --image-id <image_id>
```

For more information follow the guide: https://docs.marlin.org/oyster/build-cvm/tutorials/setup

## 🚧 Development CLI Commands

### Push to DockerHub
```bash
docker buildx build --platform linux/arm64 -t <user>/<repository>:<tag> --push .
```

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
