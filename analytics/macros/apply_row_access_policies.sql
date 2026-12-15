{% macro apply_row_access_policies(relation) -%}
  {% if execute and var('enable_row_access_policies', false) %}
    {% set project_id = target.project %}
    {% set sa_api = "serviceAccount:sa-api@" ~ project_id ~ ".iam.gserviceaccount.com" %}
    {% set sa_dbt = "serviceAccount:sa-dbt@" ~ project_id ~ ".iam.gserviceaccount.com" %}

    CREATE OR REPLACE ROW ACCESS POLICY rap_platform ON {{ relation }}
      GRANT TO ("{{ sa_api }}", "{{ sa_dbt }}")
      FILTER USING (TRUE);

    {% set groups_query %}
      select tenant_id, google_group
      from {{ ref('tenant_access_groups') }}
      where tenant_id is not null and google_group is not null
    {% endset %}
    {% set results = run_query(groups_query) %}

    {% if relation.identifier == 'dim_skills' %}
      {% set group_list = [] %}
      {% for row in results.rows %}
        {% do group_list.append('"group:' ~ row[1] ~ '"') %}
      {% endfor %}
      {% if group_list | length > 0 %}
        CREATE OR REPLACE ROW ACCESS POLICY rap_groups_dim_skills ON {{ relation }}
          GRANT TO ({{ group_list | join(', ') }})
          FILTER USING (TRUE);
      {% endif %}
    {% else %}
      {% for row in results.rows %}
        {% set tenant_id = row[0] %}
        {% set google_group = row[1] %}
        {% set short_id = tenant_id[:8] | replace('-', '') %}
        CREATE OR REPLACE ROW ACCESS POLICY rap_tenant_{{ short_id }} ON {{ relation }}
          GRANT TO ("group:{{ google_group }}")
          FILTER USING (tenant_id = "{{ tenant_id }}");
      {% endfor %}
    {% endif %}
  {% endif %}
{%- endmacro %}
