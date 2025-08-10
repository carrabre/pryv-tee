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

### 🛑 Deactivating the Virtual Environment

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

```bash
oyster-cvm list --address <wallet_address>
```

```bash
oyster-cvm verify --enclave-ip <ip> --image-id <image_id>
```

For more information follow the guide: https://docs.marlin.org/oyster/build-cvm/tutorials/setup
