"""应用配置：环境层 + 部署文件层，单一类型化入口 ``Settings``。

- 环境层（``PIES_`` 前缀环境变量）：配置文件路径、秘密、容器编排
  信息（数据库/缓存/对象目录/对外地址/进程角色/认证/调试开关）。
- 部署文件层（TOML，唯一权威）：API 与各 Worker 的非秘密应用运行参数
  （并发槽、会话空闲期限、求解策略上限、计算表单初值）。
  默认值只在 ``backend/deploy/pies.toml`` 维护，程序内不复制第二份；
  部署者以挂载文件覆盖（``PIES_DEPLOY_CONFIG_FILE`` 指向挂载路径）。

缺文件、非法 TOML、未知节/键或缺少必需项一律在 ``Settings()`` 构造
（各进程启动入口）明确失败，不回退另一套默认值。文件只在该边界解析
一次；模块之间传递已装配的类型化值，不重复校验配置。
"""

from __future__ import annotations

import logging
import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

#: 默认签名密钥(仅限开发环境; 生产必须通过 PIES_SECRET_KEY 覆盖, 见 README)
DEFAULT_DEV_SECRET_KEY = "dev-only-secret-change-me"

#: 部署配置文件路径环境变量(未设置时使用包内默认文件)。
DEPLOY_CONFIG_ENV_VAR = "PIES_DEPLOY_CONFIG_FILE"

#: 包内默认部署配置文件(仓库 backend/deploy/pies.toml，镜像 /app/deploy/pies.toml)。
DEFAULT_DEPLOY_CONFIG_FILE = Path(__file__).resolve().parent.parent / "deploy" / "pies.toml"

class _WorkerDeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    compute_slots: int = Field(gt=0)
    io_slots: int = Field(gt=0)
    build_slots: int = Field(gt=0)


class _SessionDeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ttl_minutes: int = Field(gt=0)


class _SolverDeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_timeout_seconds: int = Field(gt=0)
    max_memory_mib: int = Field(gt=0)
    max_cpu_cores: int = Field(gt=0)
    allowed_environment_vars: tuple[str, ...]


class _CalculationDeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time_limit_seconds: int = Field(gt=0)


class _StageDeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stop_grace_seconds: int = Field(ge=0, le=300)


class _DeployConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    worker: _WorkerDeployConfig
    session: _SessionDeployConfig
    solver: _SolverDeployConfig
    calculation: _CalculationDeployConfig
    stage: _StageDeployConfig


def _read_deploy_file(path: Path) -> _DeployConfig:
    """读取并做结构校验的部署 TOML（非法输入直接抛 ValueError）。"""
    if not path.is_file():
        raise ValueError(
            f"部署配置文件缺失: {path}"
            f"(以挂载文件覆盖时设置 {DEPLOY_CONFIG_ENV_VAR})"
        )
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"部署配置文件无法解析: {path}: {exc}") from exc
    try:
        return _DeployConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"部署配置文件非法: {path}: {exc}") from exc


class Settings(BaseSettings):
    """全局配置模型（唯一类型化入口；应用运行值来自部署文件）。"""

    model_config = SettingsConfigDict(env_prefix="PIES_", extra="ignore")

    # --- 环境层：编排 / 秘密 / 进程角色（可由部署环境提供）---
    #: 数据库连接串(SQLAlchemy URL, psycopg 驱动)
    db_url: str = "postgresql+psycopg://pies:pies_dev_password@localhost:5432/pies"
    #: 对象存储根目录(对象落盘位置)
    data_dir: Path = Path("/data")
    #: 签名密钥(会话令牌、下载授权 HMAC 等; 生产必须通过 PIES_SECRET_KEY
    #: 覆盖, 默认值仅限开发环境 —— 启动校验见下方 model_validator(C-04))
    secret_key: str = DEFAULT_DEV_SECRET_KEY
    #: 对外服务地址(用于生成链接)
    app_url: str = "http://localhost:8080"
    #: 首启种子管理员初始密码(仅首次种子使用, 首登后强制改密)
    default_admin_password: str = "pies-admin-initial"
    #: 外部认证提供方: disabled(内置账号) | oidc(OpenID Connect 单点登录)
    auth_provider: str = "disabled"
    #: OIDC 提供方配置(仅 auth_provider=oidc 时生效, 经 PIES_ 前缀环境变量覆盖)
    oidc_discovery_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    #: 调试模式(详细日志、异常透出等)
    debug: bool = False
    #: 部署配置文件路径(包内默认文件，或以挂载文件覆盖)
    deploy_config_file: Path = DEFAULT_DEPLOY_CONFIG_FILE
    #: 容器代理 job_runner HTTP 地址(空串表示未启用容器代理模式)
    job_runner_url: str = ""
    #: 临时计算容器共享 stage 工作根目录(与 job_runner PIES_JOB_RUNNER_STAGE_ROOT 对齐)
    stage_root: Path = Path("/data/stages")
    #: 离线官方基础套件目录(冷启动首启导入并安装官方插件, 未设置或不存在时跳过)
    official_suite_dir: Path | None = None

    @field_validator("official_suite_dir", mode="before")
    @classmethod
    def _empty_official_suite_dir_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value
    #: 是否在 backend lifespan 中启停嵌入式后台任务调度器
    embedded_scheduler: bool = False
    #: 预构建镜像分发配置（仅镜像部署模式由 docker-compose.release.yml 注入）
    image_prefix: str = ""
    infra_prefix: str = ""
    mirror: str = Field(
        default="global",
        validation_alias=AliasChoices("PIES_IMAGE_MIRROR", "PIES_MIRROR", "mirror"),
    )
    auto_upgrade_enabled: bool = False
    compose_schema_version: int = 1

    # --- 应用运行层：部署文件唯一权威（禁环境变量，禁程序内默认）---
    # 有效性约束只设在本边界一次：槽数/窗口/上限/TTL/资源上限/表单初值为正数，
    #: 计算并发槽数
    compute_slots: int = Field(exclude=True, gt=0)
    #: IO 任务并发槽数（与计算并发槽共用租约槽位表，部署可调）
    io_slots: int = Field(exclude=True, gt=0)
    #: 插件镜像后台构建并发槽数
    build_slots: int = Field(exclude=True, gt=0)
    #: 用户无操作的会话期限(分钟；真实操作续期，后台轮询不续期)
    session_ttl_minutes: int = Field(exclude=True, gt=0)
    #: 求解单次超时上限(秒)：策略上限，非单次计算默认请求
    solver_max_timeout_seconds: int = Field(exclude=True, gt=0)
    #: 求解内存允许上限(MiB)：策略上限，非硬件保证
    solver_max_memory_mib: int = Field(exclude=True, gt=0)
    #: 求解 CPU 允许上限(核)：策略上限，非硬件保证
    solver_max_cpu_cores: int = Field(exclude=True, gt=0)
    #: 允许注入的环境变量名(空 = 不允许任何环境变量)
    solver_allowed_environment_vars: tuple[str, ...] = Field(exclude=True)
    #: 新建计算配置表单 time_limit_seconds 初值(秒)；保存后属项目 revision
    calc_time_limit_seconds: int = Field(exclude=True, gt=0)
    #: 停止/取消临时容器宽限(秒)
    stage_stop_grace_seconds: int = Field(exclude=True, ge=0, le=300)

    def __init__(self, **values: Any) -> None:
        raw_path = (
            values.get("deploy_config_file")
            or os.environ.get(DEPLOY_CONFIG_ENV_VAR)
            or DEFAULT_DEPLOY_CONFIG_FILE
        )
        path = Path(raw_path)
        values["deploy_config_file"] = path
        deploy = _read_deploy_file(path)
        values.setdefault("compute_slots", deploy.worker.compute_slots)
        values.setdefault("io_slots", deploy.worker.io_slots)
        values.setdefault("build_slots", deploy.worker.build_slots)
        values.setdefault("session_ttl_minutes", deploy.session.ttl_minutes)
        values.setdefault("solver_max_timeout_seconds", deploy.solver.max_timeout_seconds)
        values.setdefault("solver_max_memory_mib", deploy.solver.max_memory_mib)
        values.setdefault("solver_max_cpu_cores", deploy.solver.max_cpu_cores)
        values.setdefault(
            "solver_allowed_environment_vars", deploy.solver.allowed_environment_vars
        )
        values.setdefault("calc_time_limit_seconds", deploy.calculation.time_limit_seconds)
        values.setdefault("stage_stop_grace_seconds", deploy.stage.stop_grace_seconds)
        try:
            super().__init__(**values)
        except ValidationError as exc:
            raise ValueError(f"部署配置文件非法: {path}: {exc}") from exc

    @property
    def sqlalchemy_url(self) -> str:
        """SQLAlchemy 引擎 URL(与 db_url 一致, 供引擎构造使用)。"""
        return self.db_url

    @model_validator(mode="after")
    def _warn_on_default_secret_key(self) -> Settings:
        """启动校验(C-04): 签名密钥仍为默认开发值时记录 warning 日志。

        不阻断开发环境启动; 生产部署必须通过 PIES_SECRET_KEY 覆盖,
        否则 OIDC state 等签名可被伪造(详见 README 安全部署说明)。
        """
        if self.secret_key == DEFAULT_DEV_SECRET_KEY:
            logger.warning(
                "PIES_SECRET_KEY 仍为默认开发值(%r), 生产环境必须设置强随机密钥, "
                "否则 OIDC state 等签名可被伪造",
                DEFAULT_DEV_SECRET_KEY,
            )
        return self


#: 模块级单例; 由 db.py 等模块直接引用
settings = Settings()
