location /yunohost/portalapi/ {
    auth_request /internal/authelia/authz;
    auth_request_set $authelia_user $upstream_http_remote_user;
    auth_request_set $authelia_redirection_url $upstream_http_location;
    error_page 401 =302 $authelia_redirection_url;

    proxy_read_timeout 30s;
    proxy_pass http://127.0.0.1:6788/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header Ynh-User $authelia_user;
    proxy_set_header Ynh-User-Email "";
    proxy_set_header Ynh-User-Fullname "";

    error_page 502 /yunohost/portalapi/error/502;
}
