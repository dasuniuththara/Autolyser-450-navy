-- ==========================================================
-- Navy Hospital - HHIMS MariaDB / MySQL Database Schema
-- Dialab Autolyser 450 & 250 Integration Specification
-- ==========================================================

CREATE DATABASE IF NOT EXISTS `hhims_navy_new` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `hhims_navy_new`;

-- 1. Analyser Master Table
CREATE TABLE IF NOT EXISTS `lims_analyser` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `MACHINE_ID` VARCHAR(50) NOT NULL UNIQUE,
    `Analyser_Name` VARCHAR(100) NOT NULL,
    `Model` VARCHAR(100) DEFAULT 'Dialab Autolyser 450 / 250',
    `Location` VARCHAR(100) DEFAULT 'Navy Hospital Biochemistry Lab',
    `Status` ENUM('ACTIVE', 'INACTIVE', 'MAINTENANCE') DEFAULT 'ACTIVE',
    `Active` TINYINT(1) NOT NULL DEFAULT 1,
    `Created_At` DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- 2. Mapping Table (Joins MachineCode to HHIMS LABID)
CREATE TABLE IF NOT EXISTS `lims_mapping` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `MACHINE_ID` VARCHAR(50) NOT NULL,
    `MachineCode` VARCHAR(50) NOT NULL,
    `LABID` VARCHAR(50) NOT NULL,
    `TestName` VARCHAR(100) DEFAULT NULL,
    `NoDecimals` INT NOT NULL DEFAULT 2,
    `LinearityRangeLow` DECIMAL(10, 4) DEFAULT NULL,
    `LinearityRangeHigh` DECIMAL(10, 4) DEFAULT NULL,
    `Unit` VARCHAR(20) DEFAULT NULL,
    `Order` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '1 = Allow order download in Host Query; 0 = Calculated test only',
    `Active` TINYINT(1) NOT NULL DEFAULT 1,
    `Created_At` DATETIME DEFAULT CURRENT_TIMESTAMP,
    `Updated_At` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY `uk_machine_code` (`MACHINE_ID`, `MachineCode`),
    INDEX `idx_machine_active` (`MACHINE_ID`, `MachineCode`, `Active`),
    CONSTRAINT `fk_mapping_analyser` FOREIGN KEY (`MACHINE_ID`) REFERENCES `lims_analyser` (`MACHINE_ID`) ON DELETE CASCADE
) ENGINE=InnoDB;

-- 3. Patient Master Table
CREATE TABLE IF NOT EXISTS `patient` (
    `HIN` VARCHAR(50) NOT NULL PRIMARY KEY COMMENT 'Hospital Identification Number',
    `NIC` VARCHAR(20) DEFAULT NULL,
    `FirstName` VARCHAR(100) NOT NULL,
    `LastName` VARCHAR(100) NOT NULL,
    `DOB` DATE DEFAULT NULL,
    `Gender` ENUM('M', 'F', 'OTHER') DEFAULT 'M',
    `Phone` VARCHAR(20) DEFAULT NULL,
    `Created_At` DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- 4. Lab Order Header Table
CREATE TABLE IF NOT EXISTS `lab_order` (
    `LAB_ORDER_ID` VARCHAR(64) NOT NULL PRIMARY KEY COMMENT 'Specimen ID / Barcode',
    `HIN` VARCHAR(50) DEFAULT NULL,
    `OrderDate` DATETIME DEFAULT CURRENT_TIMESTAMP,
    `Status` VARCHAR(50) NOT NULL DEFAULT 'PENDING' COMMENT 'PENDING, Updated, Available, COMPLETED',
    `MACHINE_ID` VARCHAR(50) DEFAULT NULL,
    `MachineResultTime` DATETIME DEFAULT NULL,
    `Created_At` DATETIME DEFAULT CURRENT_TIMESTAMP,
    `Updated_At` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX `idx_order_status` (`Status`),
    CONSTRAINT `fk_order_patient` FOREIGN KEY (`HIN`) REFERENCES `patient` (`HIN`) ON DELETE SET NULL,
    CONSTRAINT `fk_order_machine` FOREIGN KEY (`MACHINE_ID`) REFERENCES `lims_analyser` (`MACHINE_ID`) ON DELETE SET NULL
) ENGINE=InnoDB;

-- 5. Lab Order Items Table (HHIMS Test Component Details)
CREATE TABLE IF NOT EXISTS `lab_order_items` (
    `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
    `LAB_ORDER_ID` VARCHAR(64) NOT NULL,
    `LABID` VARCHAR(50) NOT NULL,
    `TestName` VARCHAR(100) DEFAULT NULL,
    `testvalue` VARCHAR(50) DEFAULT NULL COMMENT 'Processed/Formatted Result Value',
    `testunit` VARCHAR(20) DEFAULT NULL,
    `Ref_range` VARCHAR(60) DEFAULT NULL,
    `status` VARCHAR(50) NOT NULL DEFAULT 'PENDING' COMMENT 'PENDING, Available, Updated, COMPLETED',
    `Active` TINYINT(1) NOT NULL DEFAULT 1,
    `LastUpdate` DATETIME DEFAULT NULL,
    `Created_At` DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY `uk_order_labid` (`LAB_ORDER_ID`, `LABID`),
    INDEX `idx_order_item_status` (`LAB_ORDER_ID`, `LABID`, `status`)
) ENGINE=InnoDB;

-- 6. Seed Navy Analyzers & 23 Official Dialab Mappings
INSERT INTO `lims_analyser` (`MACHINE_ID`, `Analyser_Name`, `Model`, `Location`, `Status`, `Active`)
VALUES
    ('AL450', 'Dialab Autolyser 450 Biochemistry Analyzer', 'Autolyser 450', 'Navy Hospital Biochemistry Lab', 'ACTIVE', 1),
    ('AL250', 'Dialab Autolyser 250 Biochemistry Analyzer', 'Autolyser 250', 'Navy Hospital Biochemistry Lab', 'ACTIVE', 1)
ON DUPLICATE KEY UPDATE `Analyser_Name` = VALUES(`Analyser_Name`), `Active` = 1;

INSERT INTO `lims_mapping` (`MACHINE_ID`, `MachineCode`, `LABID`, `TestName`, `NoDecimals`, `LinearityRangeLow`, `LinearityRangeHigh`, `Unit`, `Order`, `Active`)
VALUES
    ('AL450', 'ALB',  '33',   'Serum Albumin',                1, 0.5000, 8.0000,    'g/dL',  1, 1),
    ('AL450', 'ALPI', '36',   'Alkaline Phosphatase (ALP)',   0, 5.0000, 1500.0000, 'U/L',   1, 1),
    ('AL450', 'AMYI', '42',   'Serum Amylase',                1, 5.0000, 2000.0000, 'U/L',   1, 1),
    ('AL450', 'BIDD', '77',   'Direct Bilirubin',             1, 0.0500, 20.0000,   'mg/dL', 1, 1),
    ('AL450', 'BILT', '137',  'Total Bilirubin',              1, 0.0500, 30.0000,   'mg/dL', 1, 1),
    ('AL450', 'CAAS', '138',  'Serum Calcium',                2, 2.0000, 20.0000,   'mg/dL', 1, 1),
    ('AL450', 'CHO',  '139',  'Total Cholesterol',            0, 10.0000, 800.0000, 'mg/dL', 1, 1),
    ('AL450', 'CK',   '66',   'Creatine Kinase (CK)',         1, 5.0000, 2000.0000, 'U/L',   1, 1),
    ('AL450', 'CREE', '71',   'Serum Creatinine',             2, 0.1000, 25.0000,   'mg/dL', 1, 1),
    ('AL450', 'CRP',  '68',   'C-Reactive Protein (CRP)',     1, 0.2000, 300.0000,  'mg/L',  0, 1),
    ('AL450', 'CRPN', '68',   'CRP (Navy Primary Code)',      1, 0.2000, 300.0000,  'mg/L',  1, 1),
    ('AL450', 'GGT',  '86',   'Gamma-GT (GGT)',               0, 2.0000, 1200.0000, 'U/L',   1, 1),
    ('AL450', 'GLU',  '80',   'Blood Glucose (FBS/RBS/PPBS)', 0, 10.0000, 600.0000, 'mg/dL', 1, 1),
    ('AL450', 'GOT',  '49',   'AST (SGOT)',                   0, 2.0000, 600.0000,  'U/L',   1, 1),
    ('AL450', 'GPT',  '39',   'ALT (SGPT)',                   0, 2.0000, 600.0000,  'U/L',   1, 1),
    ('AL450', 'HDL',  '90',   'HDL Cholesterol',              0, 3.0000, 180.0000,  'mg/dL', 1, 1),
    ('AL450', 'PHO',  '121',  'Serum Phosphorus',             2, 0.5000, 20.0000,   'mg/dL', 1, 1),
    ('AL450', 'PT',   '1081', 'Total Protein',                1, 1.0000, 15.0000,   'g/dL',  1, 1),
    ('AL450', 'TRI',  '144',  'Triglycerides',                0, 10.0000, 1000.0000,'mg/dL', 1, 1),
    ('AL450', 'UAT',  '149',  'Serum Uric Acid',              1, 0.5000, 25.0000,   'mg/dL', 1, 1),
    ('AL450', 'URE',  '1080', 'Blood Urea',                   1, 2.0000, 300.0000,  'mg/dL', 1, 1),
    ('AL450', 'LDLC', '141',  'LDL Cholesterol (Calculated)', 1, 5.0000, 500.0000,  'mg/dL', 0, 1),
    ('AL450', 'TCR',  '142',  'Total Chol / HDL Ratio',       2, 0.5000, 20.0000,   'ratio', 0, 1)
ON DUPLICATE KEY UPDATE `LABID` = VALUES(`LABID`), `Active` = 1;
