-- The firm's logo may be up to 2 MB (was 512 KB in 010_firm_logo.sql). Only loosens a check: the code live
-- before this change keeps working.

alter table firm_logo drop constraint if exists firm_logo_data_check;
alter table firm_logo add constraint firm_logo_data_check check (octet_length(data) between 1 and 2097152);
