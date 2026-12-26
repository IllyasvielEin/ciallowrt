# CialloWrt (RC01) 项目地图

## 构建红线

- **严禁在本地开发机执行全量固件编译。**
- `make -j` 的 world/image 构建统一交给 [GitHub Actions](.github/workflows/build-rc01.yml)。
- 本地构建验证限于单元测试、配置与布局校验、补丁 `git apply --check`。

## 本地快速验证

夹具用法及产物输入详见 [RC01 构建文档](docs/rc01-build.md)。在仓库根目录运行单测：

```sh
python3 -B scripts/test-rc01.py
```

- 完整回归最多并行 4 个进程，支持 `-j 1` 和 `-v`。单文件用 `python3 -B -m unittest discover -s tests/rc01 -p 'test_*.py' -v`，将模式换成目标文件名。
- 需要 BusyBox 或源码夹具时，先准备输入，再在同一 shell 运行单测。

```sh
sh scripts/rc01-verify-inputs.sh --busybox-only /tmp/rc01-test-host && . /tmp/rc01-test-host/env.sh
```

布局、配置与构建产物检查所需的输入见构建文档。

```sh
python3 -B scripts/rc01-layout.py --check-generated
sh scripts/validate-rc01-config.sh
sh scripts/validate-rc01-nand.sh "$kernel_dir" "$kernel_dir/vmlinux"
sh scripts/validate-rc01-honk-kernel.sh "$kernel_dir/.config" "$kernel_dir/vmlinux"
python3 -B scripts/verify-rc01-images.py "$target_dir"
```

## 上游同步与本地覆盖

- 同步前运行 `sh scripts/check-rc01-upstream.sh [BASE_REF] [TARGET_REF]`，预筛无关板型提交并检查覆盖冲突。
- 按 [`scripts/rc01-platform-sources.json`](scripts/rc01-platform-sources.json) 的 `local_overrides` 路径审查覆盖。严格保护以下四处：
  - `package/boot/uboot-tools/uboot-envtools/files/qualcommbe_ipq95xx`
  - `target/linux/qualcommbe/image/ipq95xx.mk`
  - `target/linux/qualcommbe/ipq95xx/base-files/lib/upgrade/platform.sh`
  - `defconfig/qualcommbe-rc01.config`
- 禁用 `qca-ppe-qos` / `xiaomi-control`，保留 `honk`、完整 `CONFIG_KERNEL_DEBUG_INFO` 与 `pstore` / `ramoops`。
- 依赖通过原生 [`feeds.conf`](config/rc01/feeds.conf) 固定 40 位 SHA，并执行补丁校验。
- 严禁新建重型逐文件快照锁或将过程交接文档入仓。
