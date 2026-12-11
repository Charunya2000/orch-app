FROM docker-baseimages.devopsrepo.kp.org/openjdk:21-ubuntu-202609-kp

# Install Python and dependencies for Oracle client
RUN apt-get update && apt-get install -y \
    python3 \
    python3-pip \
    libreoffice-writer \
    unzip \
    && (apt-get install -y libaio1t64 || apt-get install -y libaio1) \
    && ln -s /usr/bin/python3 /usr/bin/python \
    && pip install --upgrade pip \
    && rm -rf /var/lib/apt/lists/*
RUN command -v soffice && soffice --headless --version
# Security patch: Update system packages to fix CVE-2025-27363 (freetype vulnerability)
# RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install --only-upgrade -y libfreetype6 && rm -rf /var/lib/apt/lists/*

# Set up Oracle environment variables
ENV ORACLE_HOME=/opt/oracle/instantclient
ENV LD_LIBRARY_PATH=$ORACLE_HOME
ENV PATH=$ORACLE_HOME:$PATH
ENV PYTHONUNBUFFERED=1
ENV LANGGRAPH_STRICT_MSGPACK=true
ENV PORT=8080

# Create Oracle client directory
RUN mkdir -p $ORACLE_HOME

# Install Oracle Instant Client
RUN cd /tmp && \
    apt-get update && \
    apt-get install -y wget && \
    wget -O instantclient.zip "https://kpadlsaisvcuatuws2aisc.blob.core.windows.net/hptsapis/libs/instantclient-basic-linux-2.zip?sp=r&st=2026-02-05T18:23:46Z&se=2027-01-01T02:38:46Z&spr=https&sv=2024-11-04&sr=b&sig=Qese9npRdjSI3Pj72fh9ahfq1O2dmV%2BUc8I2p0sDuiE%3D" && \
    unzip instantclient.zip -d /opt/oracle/ && \
    rm instantclient.zip && \
    # Navigate to the correct nested directory
    cd /opt/oracle/instantclient-basic-linux/instantclient_21_18/ && \
    mv * $ORACLE_HOME/ && \
    # Clean up
    rm -rf /opt/oracle/instantclient-basic-linux && \
    cd $ORACLE_HOME && \
    ln -sf libclntsh.so.21.1 libclntsh.so && \
    ln -sf libocci.so.21.1 libocci.so && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*


# ===== START: ODBC Driver Installation =====
# Install ODBC Driver for SQL Server connectivity
RUN apt-get update && apt-get install -y \
    curl \
    gnupg \
    unixodbc \
    unixodbc-dev \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Add Microsoft repository for SQL Server ODBC Driver
# First determine Ubuntu version
RUN export UBUNTU_VERSION=$(cat /etc/os-release | grep -oP 'VERSION_ID="\K[^"]+') && \
    # Add Microsoft GPG key
    curl https://packages.microsoft.com/keys/microsoft.asc | apt-key add - && \
    # Previously added snippet (kept for reference):
    # Add repository for specific Ubuntu version
    # if [ "$UBUNTU_VERSION" = "24.04" ]; then \
    #     curl https://packages.microsoft.com/config/ubuntu/24.04/prod.list > /etc/apt/sources.list.d/mssql-release.list; \
    # elif [ "$UBUNTU_VERSION" = "22.04" ]; then \
    # Add repository for specific Ubuntu version
    if [ "$UBUNTU_VERSION" = "24.04" ]; then \
        curl https://packages.microsoft.com/config/ubuntu/24.04/prod.list > /etc/apt/sources.list.d/mssql-release.list; \
    elif [ "$UBUNTU_VERSION" = "22.04" ]; then \
        curl https://packages.microsoft.com/config/ubuntu/22.04/prod.list > /etc/apt/sources.list.d/mssql-release.list; \
    elif [ "$UBUNTU_VERSION" = "20.04" ]; then \
        curl https://packages.microsoft.com/config/ubuntu/20.04/prod.list > /etc/apt/sources.list.d/mssql-release.list; \
    elif [ "$UBUNTU_VERSION" = "18.04" ]; then \
        curl https://packages.microsoft.com/config/ubuntu/18.04/prod.list > /etc/apt/sources.list.d/mssql-release.list; \
    else \
        echo "Unsupported Ubuntu version: $UBUNTU_VERSION"; \
        exit 1; \
    fi

# Install SQL Server ODBC Driver
RUN apt-get update && ACCEPT_EULA=Y apt-get install -y \
    msodbcsql17 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*
# ===== END: ODBC Driver Installation =====



WORKDIR /home/python/app

# Copy application files
COPY target/aiasstsvc*.tar.gz /tmp/
RUN tar -xzf /tmp/aiasstsvc*.tar.gz -C /home/python/app --strip-components=1

# Install Python dependencies
RUN python3 -m pip install --no-cache-dir --upgrade pip 
RUN python3 -m pip install --no-cache-dir -r requirements.txt

# Create and set up the python user
RUN useradd -m -s /bin/bash python && \
    chown -R python:python /home/python/app

# Ensure oracle client is accessible to the python user
RUN chmod -R 755 $ORACLE_HOME

USER python
EXPOSE 8080

CMD ["python3", "-m", "run"]
LABEL app='aiasstsvc' TechnicalOwnerEmail='Seshadri.K.Yilayavilli@kp.org' Namespace='kp-hpts-aks-aisvc-dev'
