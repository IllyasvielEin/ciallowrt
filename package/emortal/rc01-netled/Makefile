# SPDX-License-Identifier: GPL-2.0-only
include $(TOPDIR)/rules.mk

PKG_NAME:=rc01-netled
PKG_VERSION:=1
PKG_RELEASE:=1
PKG_LICENSE:=GPL-2.0-only

include $(INCLUDE_DIR)/package.mk

define Package/rc01-netled
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=RC01 connectivity LED service
  DEPENDS:=@TARGET_qualcommbe_ipq95xx +ip +jsonfilter +ubus +uci
  PKGARCH:=all
endef

define Package/rc01-netled/description
 Show IPv4 and IPv6 ICMP reachability on the white and amber network
 LEDs of the Xiaomi RC01 (BE10000). Disabled by default.
endef

define Package/rc01-netled/conffiles
/etc/config/rc01_netled
endef

define Build/Compile
endef

define Package/rc01-netled/install
	$(INSTALL_DIR) $(1)/etc/config $(1)/etc/init.d $(1)/usr/libexec
	$(INSTALL_CONF) ./files/rc01_netled.config $(1)/etc/config/rc01_netled
	$(INSTALL_BIN) ./files/rc01-netled.init $(1)/etc/init.d/rc01-netled
	$(INSTALL_BIN) ./files/rc01-netled $(1)/usr/libexec/rc01-netled
endef

$(eval $(call BuildPackage,rc01-netled))
