-- Optional initial schema for a NEW database. Never deletes historical data.
-- Normal Ansible deployment uses the existing pmdata.pump_data table.
CREATE TABLE IF NOT EXISTS `pump_data` (
  `ts` datetime NOT NULL COMMENT 'UTC sample time',
  `water_level` float DEFAULT NULL COMMENT 'centimetres',
  `temperature` float DEFAULT NULL,
  `pump1_status` varchar(16) DEFAULT NULL,
  `pump2_status` varchar(16) DEFAULT NULL,
  `pump3_status` varchar(16) DEFAULT NULL,
  `system_status` varchar(16) DEFAULT NULL,
  PRIMARY KEY (`ts`),
  KEY `idx` (`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=latin1;
