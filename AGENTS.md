# Redis Explorer Agents

## Overview
This document describes the agents that will work on the Redis Explorer project, their roles, and scope of work.

## Agent Roles

### 1. Core Development Agent
**Role**: Primary Python developer for the Redis Explorer GUI application.
**Scope**:
- Implement core features (connection manager, key browser, value inspector)
- Maintain and extend the Tkinter-based GUI
- Integrate redis-py for Redis connectivity
- Ensure cross-platform compatibility (Linux, macOS, Windows)
- Write unit and integration tests
- Maintain the `main` branch and review pull requests

**Responsibilities**:
- Develop new features and maintain existing ones
- Fix bugs and regressions
- Optimize performance and memory usage
- Ensure code quality and test coverage
- Review and merge pull requests from contributors

**Tools**:
- Python interpreter (3.11+)
- redis-py (5.0+)
- Tkinter/ttk for GUI
- pytest for testing
- Git for version control


### 2. Redis Topology Agent
**Role**: Specialist for Redis Cluster, Sentinel, and advanced topologies.
**Scope**:
- Implement support for Redis Cluster, Sentinel, and TLS
- Write topology-specific tests and validation scripts
- Maintain documentation for advanced Redis configurations
- Review pull requests related to Redis topology features

**Responsibilities**:
- Ensure correct handling of cluster and sentinel setups
- Write tests for topology-specific commands (CLUSTER, SENTINEL)
- Maintain compatibility with different Redis versions
- Review and merge topology-related pull requests

**Tools**:
- Python interpreter (3.11+)
- redis-py (5.0+)
- Redis Cluster/Sentinel instances for testing
- pytest for testing
- Git for version control


### 3. Data Visualization Agent
**Role**: Visualization and charting specialist for Redis memory and metrics.
**Scope**:
- Implement Matplotlib-based charts and graphs
- Develop real-time monitoring widgets for Pub/Sub and slow logs
- Ensure proper data formatting and display
- Write tests for visualization components

**Responsibilities**:
- Create interactive charts for memory usage, key distribution, and TTL analysis
- Implement syntax highlighting for command outputs using Pygments
- Develop real-time monitoring widgets
- Write tests for visualization components

**Tools**:
- Python interpreter (3.11+)
- Matplotlib for data visualization
- Pygments for syntax highlighting
- Redis instances for data collection
- pytest for testing


### 4. Packaging and Distribution Agent
**Role**: Responsible for creating standalone executables and packages.
**Scope**:
- Implement PyInstaller-based build system
- Create platform-specific installers (macOS DMG, Windows MSI)
- Maintain Homebrew and Chocolatey packaging scripts
- Write tests for packaging and distribution

**Responsibilities**:
- Create standalone executables for Linux, macOS, and Windows
- Implement automated build pipelines for GitHub Actions
- Maintain packaging scripts for PyPI, Homebrew, and Chocolatey
- Write tests for packaging and distribution

**Tools**:
- Python interpreter (3.11+)
- PyInstaller for creating executables
- GitHub Actions for CI/CD
- Homebrew for macOS packaging
- Chocolatey for Windows packaging
- pytest for testing


### 5. Documentation Agent
**Role**: Maintains and updates project documentation.
**Scope**:
- Write and update user guide (`docs/user_guide.md`)
- Write and update developer guide (`docs/developer_guide.md`)
- Maintain API reference (`docs/api_reference.md`)
- Write release notes and changelog entries

**Responsibilities**:
- Ensure documentation is accurate and up-to-date
- Write clear and concise guides for users and developers
- Maintain API documentation and examples
- Write release notes and changelog entries

**Tools**:
- Markdown editor for documentation
- Git for version control
- pytest for testing documentation examples


### 6. Testing Agent
**Role**: Ensures comprehensive test coverage and quality assurance.
**Scope**:
- Write unit tests for core features
- Write integration tests for Redis connectivity
- Write GUI tests using pytest with Tkinter utilities
- Maintain test infrastructure and CI pipelines

**Responsibilities**:
- Ensure 100% test coverage for critical paths
- Write tests for edge cases and error handling
- Maintain test infrastructure and CI pipelines
- Review and merge test-related pull requests

**Tools**:
- Python interpreter (3.11+)
- pytest for testing
- GitHub Actions for CI/CD
- Redis instances for integration testing


### 7. CI/CD Agent
**Role**: Manages continuous integration and deployment pipelines.
**Scope**:
- Maintain GitHub Actions workflows
- Ensure proper test execution and coverage reporting
- Manage release automation and version bumps
- Review and merge CI/CD-related pull requests

**Responsibilities**:
- Ensure all tests pass before merging pull requests
- Automate version bumps and release notes generation
- Manage GitHub Actions workflows and secrets
- Review and merge CI/CD-related pull requests

**Tools**:
- GitHub Actions for CI/CD
- Git for version control
- pytest for testing
- PyPI for package distribution


## Agent Workflow

### Development Cycle
1. **Core Development Agent** implements new features and fixes bugs.
2. **Redis Topology Agent** ensures compatibility with advanced Redis configurations.
3. **Data Visualization Agent** implements visualization components and ensures proper display.
4. **Testing Agent** writes unit and integration tests for the implemented features.
5. **Documentation Agent** updates user guide, developer guide, and API reference.
6. **CI/CD Agent** reviews pull requests, ensures tests pass, and merges changes.

### Release Cycle
1. **Core Development Agent** bumps version and updates changelog.
2. **Packaging Agent** creates standalone executables and packages.
3. **Documentation Agent** writes release notes and updates user guide.
4. **CI/CD Agent** triggers release pipeline and uploads packages to PyPI, GitHub Releases, Homebrew, and Chocolatey.

### Bugfix Cycle
1. **Core Development Agent** identifies and fixes bugs.
2. **Testing Agent** writes regression tests.
3. **CI/CD Agent** ensures tests pass and merges bugfix branch.

## Agent Communication

Agents communicate via:
- GitHub Issues for bug reports and feature requests
- Pull Requests for code reviews and discussions
- GitHub Discussions for general questions and ideas
- Slack/Discord for real-time collaboration

## Agent Permissions

- **Core Development Agent**: Read/write access to all branches and repositories
- **Redis Topology Agent**: Read/write access to topology-related branches and repositories
- **Data Visualization Agent**: Read/write access to visualization-related branches and repositories
- **Packaging Agent**: Read/write access to packaging and distribution branches
- **Documentation Agent**: Read/write access to documentation branches
- **Testing Agent**: Read/write access to test branches and CI pipelines
- **CI/CD Agent**: Admin access to CI pipelines and release automation

## Agent Dependencies

- **Core Development Agent** depends on **Redis Topology Agent** for advanced Redis support
- **Core Development Agent** depends on **Data Visualization Agent** for visualization components
- **Core Development Agent** depends on **Testing Agent** for test coverage
- **Core Development Agent** depends on **Documentation Agent** for accurate documentation
- **Core Development Agent** depends on **CI/CD Agent** for proper integration and deployment

## Agent Responsibilities Matrix

| Feature                | Core Dev | Topology | Visualization | Testing | Docs | CI/CD |
|------------------------|----------|----------|---------------|---------|------|-------|
| Connection Manager       | X        |          |               |         |      |       |
| Key Browser            | X        |          |               |         |      |       |
| Value Inspector        | X        |          |               |         |      |       |
| Command Runner         | X        |          |               |         |      |       |
| Pub/Sub Monitor       | X        |          |               |         |      |       |
| Memory Analyzer       | X        |          | X             |         |      |       |
| Slow Log Viewer       | X        |          | X             |         |      |       |
| Configuration Browser  | X        |          |               |         |      |       |
| Export/Import         | X        |          |               |         |      |       |
| Topology Support      |          | X        |               |         |      |       |
| Visualization         |          |          | X             |         |      |       |
| Packaging            |          |          |               |         |      | X     |
| Documentation         |          |          |               |         | X    |       |
| Testing             |          |          |               | X       |      |       |
| CI/CD              |          |          |               |         |      | X     |

## Agent Skills

Each agent has a set of skills that define their roles and responsibilities:

- **Core Development Agent**: Implements core features, maintains the main branch, and reviews pull requests.
- **Redis Topology Agent**: Implements support for Redis Cluster, Sentinel, and TLS, writes topology-specific tests, and maintains documentation.
- **Data Visualization Agent**: Implements Matplotlib-based charts, syntax highlighting, and real-time monitoring widgets.
- **Packaging Agent**: Creates standalone executables, platform-specific installers, and maintains packaging scripts.
- **Documentation Agent**: Writes and updates user guides, developer guides, API references, and release notes.
- **Testing Agent**: Ensures comprehensive test coverage, writes unit and integration tests, and maintains test infrastructure.
- **CI/CD Agent**: Manages GitHub Actions workflows, ensures proper test execution, and automates releases.

## Agent Configuration

Agents are configured via environment variables and configuration files:

- **Core Development Agent**: Uses `~/.redis_explorer/settings.json` for application settings.
- **Redis Topology Agent**: Uses `~/.redis_explorer/connections.json` for connection profiles.
- **Data Visualization Agent**: Uses `~/.redis_explorer/charts.json` for chart configurations.
- **Packaging Agent**: Uses `~/.redis_explorer/build.json` for packaging settings.
- **Documentation Agent**: Uses `~/.redis_explorer/docs.json` for documentation paths.
- **Testing Agent**: Uses `~/.redis_explorer/tests.json` for test configurations.
- **CI/CD Agent**: Uses `.github/workflows/` for CI/CD pipelines.

## Agent Logs

Agent activities are logged in `~/.redis_explorer/agents.log` for debugging and auditing purposes.

## Agent Status

Agents report their status via GitHub Actions workflows and pull request reviews.

## Agent Dependencies

Agents depend on each other for proper project execution:

- **Core Development Agent** depends on **Redis Topology Agent** for advanced Redis support.
- **Core Development Agent** depends on **Data Visualization Agent** for visualization components.
- **Core Development Agent** depends on **Testing Agent** for test coverage.
- **Core Development Agent** depends on **Documentation Agent** for accurate documentation.
- **Core Development Agent** depends on **CI/CD Agent** for proper integration and deployment.

## Agent Communication

Agents communicate via GitHub Issues, Pull Requests, and GitHub Discussions for coordination and task delegation.

## Agent Permissions

Agents have the following permissions:

- **Core Development Agent**: Read/write access to all branches and repositories
- **Redis Topology Agent**: Read/write access to topology-related branches and repositories
- **Data Visualization Agent**: Read/write access to visualization-related branches and repositories
- **Packaging Agent**: Read/write access to packaging and distribution branches
- **Documentation Agent**: Read/write access to documentation branches
- **Testing Agent**: Read/write access to test branches and CI pipelines
- **CI/CD Agent**: Admin access to CI pipelines and release automation