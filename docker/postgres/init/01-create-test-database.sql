-- A dedicated database for automated tests, so test runs (which create and drop
-- schema) never touch your development data.
CREATE DATABASE workbench_test;
