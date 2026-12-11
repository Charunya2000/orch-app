# AI Orchestration API

A comprehensive AI-powered enterprise platform delivering intelligent automation and analysis across multiple business domains, including case management, ROM estimation, performance testing, document processing, and healthcare compliance.

## Overview

The AI Orchestration API is a FastAPI-based microservices platform that leverages advanced AI capabilities to automate and enhance critical business processes. The platform seamlessly integrates with Azure cloud services, AI models, and diverse data sources to deliver intelligent insights and comprehensive workflow automation.

**Architecture**: FastAPI + Python | Azure Cosmos DB/MongoDB | Azure Blob Storage | OpenAI GPT Models

## Core Modules

### 🔍 Case360 (`app/case360_`)
**Intelligent Case Management and Analysis System**

Advanced AI-powered case analysis platform featuring multi-document processing, evidence correlation, and automated insights generation for comprehensive case management workflows.

**Key APIs:**
- `POST /api/case360/analyze` - Analyze case documents and evidence
- `GET /api/case360/cases` - Retrieve case listings and summaries
- `GET /api/case360/insights/{case_id}` - Generate AI-powered case insights

---

### 💰 ROM - Rough Order of Magnitude (`app/ROM`)
**AI-Powered Project Estimation and Cost Analysis**

Sophisticated project estimation system that generates detailed ROM estimates with comprehensive cost breakdowns, resource allocation, and executive summaries for strategic planning and budgeting.

**Key Features:**
- Intelligent project scope analysis and multi-vendor cost estimation
- Multi-format file support (PPTX, PNG, documents)
- Post-completion modification and refinement capabilities
- AI-generated executive summaries and recommendations

**Primary API:**
- `POST /api/rom/process-input` - Initialize comprehensive ROM analysis with project details and files

**Additional Capabilities:**
The ROM system provides a complete suite of APIs under `/api/rom` for session management, workflow control, post-completion modifications, data retrieval, and executive reporting. Full API documentation available at `/docs`.

**Workflow:** Input Processing → Details Extraction → ROM Generation → Summary Generation → Final Deliverable

---

### 🏥 Medicaid (`app/medicaid`)
**Healthcare Requirements and Revenue Cycle Management Analysis**

Specialized system for automated Medicaid documentation processing, intelligent requirement extraction, version comparison, and comprehensive Revenue Cycle Management (RCM) analysis.

**Key APIs:**
- `POST /medicaid/extract` - Extract structured requirements from Medicaid documents
- `POST /medicaid/compare` - Compare and analyze requirement version changes
- `POST /medicaid/rcm/analyze` - Perform detailed RCM document section analysis
- `POST /medicaid/summarize` - Generate comprehensive document summaries

---

### 🏪 HI POS (`app/hi_pos`)
**Healthcare Point of Sale System Integration and Analysis**

Comprehensive healthcare Point of Sale system integration platform featuring advanced multi-turn conversation capabilities, transaction analysis, and intelligent workflow automation.

**Key APIs:**
- `POST /api/hipos/analyze` - Perform comprehensive POS transaction analysis
- `POST /api/hipos/multi-turn` - Process multi-turn conversational workflows

---

### 📊 DMSS - Document Management and Search System (`app/dmss`)
**Advanced Document Processing, RAG, and Analytics Platform**

Enterprise-grade document management system featuring sophisticated RAG (Retrieval Augmented Generation) capabilities, comprehensive Excel processing, and intelligent search functionality.

**Key Features:**
- Advanced document ingestion and intelligent processing
- AI-powered RAG (Retrieval Augmented Generation) search capabilities
- Comprehensive Excel analytics and automated export functionality

**Key APIs:**
- `POST /api/dmss/process` - Process and intelligently ingest documents
- `POST /api/dmss/search` - Execute RAG-powered semantic document search
- `POST /api/dmss/export` - Export processed analytics data to Excel

---

### ⚡ PTS - Performance Testing Analysis (`app/pts`)
**Comprehensive Performance Testing Data Analysis and Intelligence Platform**

Advanced performance testing analysis system that processes and analyzes data from multiple enterprise sources including LoadRunner, Dynatrace, and Azure Application Insights, providing intelligent threshold-based analysis and executive reporting.

**Key Features:**
- Multi-source data ingestion and integration (LoadRunner, Dynatrace, Azure Application Insights)
- Intelligent threshold-based analysis with automated alerting
- AI-generated executive summaries and performance recommendations

**Key APIs:**
- `POST /api/pts/analyze` - Initiate comprehensive performance testing analysis
- `GET /api/pts/sessions` - Retrieve active analysis sessions and status
- `DELETE /api/pts/session/{session_id}` - Remove completed analysis sessions

---

### 🔧 MCP Servers (`app/mcpservers`)
**Model Context Protocol Integration Layer**

Sophisticated integration layer for Model Context Protocol servers that enables extended AI capabilities, advanced tool integration, and seamless interoperability with external AI systems.

---

## Additional Enterprise Capabilities

### Test Data Generation
Intelligent automated test data generation system supporting diverse business scenarios, compliance requirements, and comprehensive testing workflows.

### Document Processing & Ingestion
Enterprise-grade document processing pipeline supporting multiple file formats with AI-powered content extraction, intelligent categorization, and automated metadata generation.

## Platform Access & Environment

**Production Environment:**
The platform is accessible at `https://{ENV}-aisvcms-bff-1.aisvc.aksnp.azure.kp.org/` where `{ENV}` represents the target environment (e.g., 'dev', 'uat', 'prod').

**Development Environment:**
Local development and testing environment operates at `http://localhost:8080`.

**Interactive Documentation:**
Comprehensive API documentation and testing interface is available at `/docs` across all environments.

## API Documentation & Standards

The platform provides comprehensive interactive API documentation through OpenAPI specifications. Each module includes detailed endpoint documentation, request/response schemas, and interactive testing capabilities accessible via the `/docs` endpoint.

## Enterprise Architecture & Scalability

This platform is architected for enterprise-scale deployments featuring:
- **Robust Error Handling**: Comprehensive error management and graceful failure handling
- **Advanced Logging & Monitoring**: Enterprise-grade observability and performance tracking
- **Microservices Architecture**: Each module operates independently and can be scaled individually
- **Cloud-Native Design**: Optimized for Azure cloud infrastructure with containerized deployment support
